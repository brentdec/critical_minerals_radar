"""Replay-safe import of the file-backed Radar contracts into Django."""

from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from apps.events.models import CandidateDecision, ProjectEvent, ProjectSnapshot
from apps.projects.models import Material, Project, ProjectMaterial, ProjectSignal, ProjectWatchTrigger
from critical_minerals_radar.events import is_doj_supplemental_record
from critical_minerals_radar.monitoring import MonitoringError, candidate_projection_snapshot, load_registry
from critical_minerals_radar.normalization import calculate_priority_score

from ..models import CandidateEvent, ImportRun, ProjectSourceLink, Source, SourceFetch, SourceMonitor


class BootstrapDataError(RuntimeError):
    """Raised when the preserved file contracts cannot be imported safely."""


REQUIRED_PATHS = (
    "data/normalized/projects.csv",
    "data/normalized/project_materials.csv",
    "data/normalized/project_signals.csv",
    "data/normalized/sources.csv",
    "data/normalized/project_source_links.csv",
    "data/normalized/project_watch_triggers.csv",
    "data/monitoring/source_registry.csv",
    "snapshots/2026-08-31/manifest.json",
    "snapshots/2026-08-31/normalized/project_snapshots.csv",
)


def _projection_snapshot(root: Path) -> str:
    try:
        definitions = load_registry(
            root / "data/monitoring/source_registry.csv",
            canonical_sources_path=root / "data/normalized/sources.csv",
            canonical_projects_path=root / "data/normalized/projects.csv",
        )
        return candidate_projection_snapshot(definitions, state_root=root / "data/monitoring")
    except (MonitoringError, OSError, ValueError):
        raise BootstrapDataError("Receipt/candidate projection held; reconcile evidence before import.") from None


def bootstrap_repository(*, root: Path | None = None, dry_run: bool = False) -> dict[str, int]:
    """Import preserved repository state without changing source files."""

    repository_root = (root or settings.BASE_DIR).resolve()
    missing = [relative for relative in REQUIRED_PATHS if not (repository_root / relative).is_file()]
    if missing:
        raise BootstrapDataError(f"Required bootstrap files are missing: {', '.join(missing)}")

    manifest_path = repository_root / "snapshots/2026-08-31/manifest.json"
    manifest_sha256 = _sha256(manifest_path.read_bytes())
    run = None if dry_run else ImportRun.objects.create(source_manifest_sha256=manifest_sha256)
    counts: Counter[str] = Counter()

    try:
        with transaction.atomic():
            projection_before = _projection_snapshot(repository_root)
            _import_projects(repository_root, counts)
            _import_sources(repository_root, counts)
            _import_source_links(repository_root, counts)
            _import_monitors(repository_root, counts)
            _import_fetches(repository_root, counts)
            _import_candidates(repository_root, counts)
            _import_events(repository_root, counts)
            _import_decisions(repository_root, counts)
            _reconcile_project_state(repository_root)
            _import_snapshots(repository_root, counts)
            if _projection_snapshot(repository_root) != projection_before:
                raise BootstrapDataError("Receipt/candidate projection changed during import; transaction held.")
            if dry_run:
                transaction.set_rollback(True)
    except Exception as exc:
        if run is not None:
            run.status = ImportRun.Status.FAILED
            run.completed_at = timezone.now()
            run.counts = dict(counts)
            run.error = str(exc)
            run.save(update_fields=["status", "completed_at", "counts", "error"])
        raise

    if run is not None:
        run.status = ImportRun.Status.SUCCEEDED
        run.completed_at = timezone.now()
        run.counts = dict(counts)
        run.save(update_fields=["status", "completed_at", "counts"])
    return dict(sorted(counts.items()))


def _import_projects(root: Path, counts: Counter[str]) -> None:
    for row in _read_csv(root / "data/normalized/projects.csv"):
        identity = {
            "project_name": row["project_name"],
            "operator": row["operator"],
            "asset_type": row["asset_type"],
            "country": row["country"],
            "region": row["region"],
        }
        baseline_state = {
            "current_stage": row["current_stage"],
            "stage_confidence": row["stage_confidence"],
            "strategic_importance": int(row["strategic_importance"]),
            "project_maturity": int(row["project_maturity"]),
            "momentum": int(row["momentum"]),
            "capital_strength": int(row["capital_strength"]),
            "bottleneck_impact": int(row["bottleneck_impact"]),
            "overall_priority": int(row["overall_priority"]),
            "last_checked_at": _date(row["last_checked_at"]),
        }
        project, created = Project.objects.get_or_create(
            project_id=row["project_id"],
            defaults={**identity, **baseline_state},
        )
        if not created:
            updates = identity
            if not ProjectEvent.objects.filter(project_id=project.project_id).exists():
                updates = {**updates, **baseline_state}
            changed_fields = []
            for field, value in updates.items():
                if getattr(project, field) != value:
                    setattr(project, field, value)
                    changed_fields.append(field)
            if changed_fields:
                project.save(update_fields=[*changed_fields, "updated_at"])
        counts["projects"] += 1

    for row in _read_csv(root / "data/normalized/project_materials.csv"):
        material, _ = Material.objects.update_or_create(name=row["material"])
        ProjectMaterial.objects.update_or_create(
            project_id=row["project_id"],
            ordinal=int(row["ordinal"]),
            defaults={"material": material},
        )
        counts["project_materials"] += 1

    for row in _read_csv(root / "data/normalized/project_signals.csv"):
        ProjectSignal.objects.update_or_create(
            signal_id=row["signal_id"],
            defaults={
                "project_id": row["project_id"],
                "signal_date": _date(row["signal_date"]),
                "summary": row["summary"],
                "issue_angle": row["issue_angle"],
                "confidence": row["confidence"],
            },
        )
        counts["project_signals"] += 1

    for row in _read_csv(root / "data/normalized/project_watch_triggers.csv"):
        ProjectWatchTrigger.objects.update_or_create(
            project_id=row["project_id"],
            ordinal=int(row["ordinal"]),
            defaults={"trigger": row["trigger"]},
        )
        counts["project_watch_triggers"] += 1


def _import_sources(root: Path, counts: Counter[str]) -> None:
    imported_source_ids: set[str] = set()
    for row in _read_csv(root / "data/normalized/sources.csv"):
        source, created = Source.objects.get_or_create(source_id=row["source_id"], defaults={"url": row["url"]})
        if not created and source.url != row["url"]:
            raise BootstrapDataError(f"Source ID {source.source_id} maps to conflicting canonical URLs.")
        imported_source_ids.add(row["source_id"])

    for row in _read_csv(root / "data/monitoring/source_registry.csv"):
        source, created = Source.objects.get_or_create(
            source_id=row["source_id"],
            defaults={
                "url": row["url"],
                "source_type": row["source_type"],
                "owner": row["owner"],
                "reliability": int(row["reliability"]),
            },
        )
        if not created and source.url != row["url"]:
            raise BootstrapDataError(f"Source ID {source.source_id} maps to conflicting registry URLs.")
        source.source_type = row["source_type"]
        source.owner = row["owner"]
        source.reliability = int(row["reliability"])
        source.save(update_fields=["source_type", "owner", "reliability", "updated_at"])
        imported_source_ids.add(row["source_id"])
    counts["sources"] = len(imported_source_ids)


def _import_source_links(root: Path, counts: Counter[str]) -> None:
    for row in _read_csv(root / "data/normalized/project_source_links.csv"):
        ProjectSourceLink.objects.update_or_create(
            signal_id=row["signal_id"],
            source_role=row["source_role"],
            defaults={"project_id": row["project_id"], "source_id": row["source_id"]},
        )
        counts["project_source_links"] += 1


def _import_monitors(root: Path, counts: Counter[str]) -> None:
    for row in _read_csv(root / "data/monitoring/source_registry.csv"):
        SourceMonitor.objects.update_or_create(
            source_id=row["source_id"],
            defaults={
                "project_id": row["project_id"],
                "refresh_cadence": row["refresh_cadence"],
                "parser_strategy": row["parser_strategy"],
                "active": _boolean(row["active"]),
            },
        )
        counts["source_monitors"] += 1


def _import_fetches(root: Path, counts: Counter[str]) -> None:
    records = [_read_json(path) for path in sorted((root / "data/monitoring/fetches").glob("*/fetch-*.json"))]
    for record in records:
        _immutable_upsert(
            SourceFetch,
            {"fetch_id": record["fetch_id"]},
            {
                "source_id": record["source_id"],
                "project_id": record["project_id"],
                "fetched_at": _datetime(record["fetched_at"]),
                "status": record["status"],
                "requested_url": record["requested_url"],
                "final_url": record["final_url"],
                "http_status": _optional_int(record.get("http_status")),
                "content_type": record.get("content_type", ""),
                "content_length": int(record.get("content_length", 0)),
                "content_sha256": record["content_sha256"],
                "semantic_sha256": record["semantic_sha256"],
                "semantic_character_count": int(record.get("semantic_character_count", 0)),
                "etag": record.get("etag", ""),
                "last_modified": record.get("last_modified", ""),
                "archive_path": record["archive_path"],
                "previous_fetch": None,
                "previous_semantic_sha256": record.get("previous_semantic_sha256", ""),
                "exact_content_changed": bool(record.get("exact_content_changed", False)),
                "change_kind": record["change_kind"],
                "raw_record": record,
            },
            label="source fetch",
            ignored_fields={"previous_fetch"},
        )
        counts["source_fetches"] += 1

    for record in records:
        previous_fetch_id = record.get("previous_fetch_id")
        if previous_fetch_id:
            fetch = SourceFetch.objects.get(fetch_id=record["fetch_id"])
            if fetch.previous_fetch_id not in {None, previous_fetch_id}:
                raise BootstrapDataError(f"Source fetch {fetch.fetch_id} has conflicting prior evidence.")
            if fetch.previous_fetch_id is None:
                fetch.previous_fetch_id = previous_fetch_id
                fetch.save(update_fields=["previous_fetch"])


def _import_candidates(root: Path, counts: Counter[str]) -> None:
    for path in sorted((root / "data/monitoring/candidates").glob("candidate-*.json")):
        record = _read_json(path)
        evidence = record["evidence"]
        _immutable_upsert(
            CandidateEvent,
            {"candidate_id": record["candidate_id"]},
            {
                "project_id": record["project_id"],
                "source_id": record["source_id"],
                "detected_at": _datetime(record["detected_at"]),
                "status": record["status"],
                "change_summary": record["change_summary"],
                "previous_fetch_id": evidence["previous_fetch_id"],
                "current_fetch_id": evidence["current_fetch_id"],
                "source_record": record["source"],
                "evidence": evidence,
                "raw_record": record,
            },
            label="candidate event",
        )
        counts["candidate_events"] += 1


def _require_original_release_for_import(record: dict[str, Any], candidate: CandidateEvent | None = None) -> None:
    """Hold metadata-only DOJ positive event/decision imports and replays."""
    from apps.events.services.review import _is_doj_candidate

    if is_doj_supplemental_record(record) or (candidate is not None and _is_doj_candidate(candidate)):
        raise BootstrapDataError("DOJ title-index event held; original-release verification required.")


def _import_candidate_reference(candidate_id: str) -> CandidateEvent | None:
    return CandidateEvent.objects.select_related(
        "source", "previous_fetch__source", "current_fetch__source",
    ).filter(candidate_id=candidate_id).first()


def _import_events(root: Path, counts: Counter[str]) -> None:
    for path in sorted((root / "data/events").glob("event-*.json")):
        record = _read_json(path)
        _require_original_release_for_import(record, _import_candidate_reference(record["candidate_id"]))
        _immutable_upsert(
            ProjectEvent,
            {"event_id": record["event_id"]},
            {
                "candidate_id": record["candidate_id"],
                "project_id": record["project_id"],
                "source_id": record["source_id"],
                "event_date": _date(record["event_date"]),
                "detected_at": _datetime(record["detected_at"]),
                "reviewed_at": _datetime(record["reviewed_at"]),
                "reviewer": record["reviewer"],
                "event_type": record["event_type"],
                "direction": record["direction"],
                "severity": int(record["severity"]),
                "stage_before": record.get("stage_before", ""),
                "stage_after": record.get("stage_after", ""),
                "summary": record["summary"],
                "why_it_matters": record["why_it_matters"],
                "source_url": record["source_url"],
                "source_tier": record["source_tier"],
                "confidence": record["confidence"],
                "score_updates": record.get("score_updates", {}),
                "evidence": record["evidence"],
                "raw_record": record,
            },
            label="project event",
        )
        counts["project_events"] += 1


def _import_decisions(root: Path, counts: Counter[str]) -> None:
    for path in sorted((root / "data/monitoring/decisions").glob("candidate-*.json")):
        record = _read_json(path)
        if record["decision"] == CandidateDecision.Decision.ACCEPTED:
            _require_original_release_for_import(record, _import_candidate_reference(record["candidate_id"]))
        _immutable_upsert(
            CandidateDecision,
            {"decision_id": record["decision_id"]},
            {
                "candidate_id": record["candidate_id"],
                "decision": record["decision"],
                "event_id": record.get("event_id") or None,
                "reviewed_at": _datetime(record["reviewed_at"]),
                "reviewer": record["reviewer"],
                "reason": record["reason"],
                "evidence_verified": bool(record.get("evidence_verified", False)),
                "raw_record": record,
            },
            label="candidate decision",
        )
        counts["candidate_decisions"] += 1


def _reconcile_project_state(root: Path) -> None:
    """Replay immutable events over the baseline without erasing analyst-approved state."""

    baseline = {
        row["project_id"]: row for row in _read_csv(root / "data/normalized/projects.csv")
    }
    score_fields = (
        "strategic_importance",
        "project_maturity",
        "momentum",
        "capital_strength",
        "bottleneck_impact",
    )
    projects = Project.objects.filter(events__isnull=False).distinct()
    for project in projects:
        row = baseline.get(project.project_id)
        if row is None:
            raise BootstrapDataError(
                f"Project {project.project_id} has events but is absent from the normalized baseline."
            )
        state: dict[str, Any] = {
            "current_stage": row["current_stage"],
            "stage_confidence": row["stage_confidence"],
            **{field: int(row[field]) for field in score_fields},
        }
        last_checked_at = _date(row["last_checked_at"])
        events = ProjectEvent.objects.filter(project=project).select_related(
            "candidate__source", "candidate__previous_fetch__source", "candidate__current_fetch__source",
        ).order_by("event_date", "reviewed_at", "event_id")
        for event in events:
            _require_original_release_for_import(
                {"source_id": event.source_id, "source_url": event.source_url, "evidence": event.evidence},
                event.candidate,
            )
            _require_original_release_for_import(event.raw_record)
            if event.stage_after:
                state["current_stage"] = event.stage_after
                state["stage_confidence"] = event.confidence
            for field, value in event.score_updates.items():
                if field not in score_fields or not isinstance(value, int) or isinstance(value, bool):
                    raise BootstrapDataError(
                        f"Project event {event.event_id} contains an invalid score update for {field}."
                    )
                if value not in {1, 2, 3, 4, 5}:
                    raise BootstrapDataError(
                        f"Project event {event.event_id} contains an out-of-range score for {field}."
                    )
                state[field] = value
            decision_snapshot_date = ""
            if hasattr(event, "decision"):
                decision_snapshot_date = event.decision.raw_record.get("snapshot_date", "")
            event_state_date = (
                _date(decision_snapshot_date)
                if decision_snapshot_date
                else timezone.localdate(event.reviewed_at)
            )
            last_checked_at = max(last_checked_at, event_state_date)
        state["overall_priority"] = calculate_priority_score(
            {field: state[field] for field in score_fields}
        )
        state["last_checked_at"] = last_checked_at
        changed_fields = []
        for field, value in state.items():
            if getattr(project, field) != value:
                setattr(project, field, value)
                changed_fields.append(field)
        if changed_fields:
            project.save(update_fields=[*changed_fields, "updated_at"])


def _import_snapshots(root: Path, counts: Counter[str]) -> None:
    for directory in sorted(path for path in (root / "snapshots").iterdir() if path.is_dir()):
        manifest_path = directory / "manifest.json"
        if not manifest_path.is_file():
            continue
        snapshot_path = directory / "normalized/project_snapshots.csv"
        if not snapshot_path.is_file():
            snapshot_path = directory / "project_snapshots.csv"
        if not snapshot_path.is_file():
            continue
        manifest_sha256 = _sha256(manifest_path.read_bytes())
        relative_path = snapshot_path.relative_to(root).as_posix()
        for row in _read_csv(snapshot_path):
            _immutable_upsert(
                ProjectSnapshot,
                {"snapshot_id": row["snapshot_id"]},
                {
                    "snapshot_date": _date(row["snapshot_date"]),
                    "project_id": row["project_id"],
                    "batch": None,
                    "origin": ProjectSnapshot.Origin.FILE_IMPORT,
                    "stage": row["stage"],
                    "scores": json.loads(row["scores_json"]),
                    "known_bottlenecks": json.loads(row["known_bottlenecks_json"]),
                    "latest_signal_id": row.get("latest_signal_id") or None,
                    "latest_event_id": row.get("latest_event_id") or None,
                    "row_hash": row["row_hash"],
                    "source_snapshot_path": relative_path,
                    "source_manifest_sha256": manifest_sha256,
                },
                label="project snapshot",
            )
            counts["project_snapshots"] += 1


def _read_csv(path: Path) -> Iterable[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        yield from csv.DictReader(handle)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _date(value: str):
    parsed = parse_date(value)
    if parsed is None:
        raise BootstrapDataError(f"Invalid date: {value!r}")
    return parsed


def _datetime(value: str):
    parsed = parse_datetime(value)
    if parsed is None:
        raise BootstrapDataError(f"Invalid datetime: {value!r}")
    return parsed


def _optional_int(value: Any) -> int | None:
    return None if value in {None, ""} else int(value)


def _boolean(value: str) -> bool:
    lowered = value.strip().casefold()
    if lowered not in {"true", "false"}:
        raise BootstrapDataError(f"Invalid boolean: {value!r}")
    return lowered == "true"


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _immutable_upsert(
    model,
    lookup: dict[str, Any],
    defaults: dict[str, Any],
    *,
    label: str,
    ignored_fields: set[str] | None = None,
) -> None:
    instance, created = model.objects.get_or_create(**lookup, defaults=defaults)
    if created:
        return
    ignored = ignored_fields or set()
    conflicts = [
        field
        for field, expected in defaults.items()
        if field not in ignored and getattr(instance, field) != expected
    ]
    if conflicts:
        identity = ", ".join(f"{key}={value}" for key, value in lookup.items())
        raise BootstrapDataError(f"Existing {label} has conflicting fields ({identity}): {conflicts}")
