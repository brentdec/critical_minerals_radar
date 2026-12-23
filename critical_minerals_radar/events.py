"""Analyst decisions, append-only project events, and event-adjusted snapshots."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
from typing import Any

from .monitoring import (
    STIBNITE_DOJ_SOURCE_ID,
    STIBNITE_DOJ_URL,
    MonitoringError,
    load_candidate,
    verify_evidence,
)
from .normalization import (
    TABLE_FIELDS,
    SnapshotIntegrityError,
    calculate_priority_score,
    normalize_seed,
    verify_snapshot,
)

EVENT_SCHEMA_VERSION = "critical-minerals-radar.project-event.v1"
DECISION_SCHEMA_VERSION = "critical-minerals-radar.candidate-decision.v1"
EVENT_SNAPSHOT_SCHEMA_VERSION = "critical-minerals-radar.event-snapshot.v1"

EVENT_TYPES = {
    "permitting_fast41_added",
    "permitting_milestone_positive",
    "permitting_delay_or_litigation",
    "financing_commitment",
    "financing_risk",
    "offtake_signed",
    "strategic_investor",
    "ownership_change",
    "technical_report",
    "construction_start",
    "construction_delay",
    "production_start_or_restart",
    "processing_capacity_added",
    "infrastructure_access",
    "community_or_indigenous_agreement",
    "community_or_indigenous_opposition",
}
DIRECTIONS = {"positive", "negative", "mixed", "neutral"}
CONFIDENCE_VALUES = {"high", "medium", "low"}
STAGES = {"exploration", "feasibility", "permitting", "financing", "construction", "production", "restart", "paused"}
SCORE_FIELDS = (
    "strategic_importance",
    "project_maturity",
    "momentum",
    "capital_strength",
    "bottleneck_impact",
)

EVENT_TABLE_FIELDS = (
    "event_id",
    "candidate_id",
    "project_id",
    "event_date",
    "detected_at",
    "event_type",
    "direction",
    "severity",
    "stage_before",
    "stage_after",
    "summary",
    "why_it_matters",
    "source_url",
    "source_tier",
    "confidence",
    "current_archive_path",
    "current_content_sha256",
)

EVENT_SNAPSHOT_FIELDS = (
    "snapshot_id",
    "snapshot_date",
    "project_id",
    "stage",
    "scores_json",
    "known_bottlenecks_json",
    "latest_event_id",
    "row_hash",
)


class EventStoreError(RuntimeError):
    """Raised when an analyst decision, event, or event snapshot is invalid."""


def is_doj_supplemental_record(record: dict[str, Any]) -> bool:
    """Detect the DOJ title-index lane from source identity or retained evidence markers."""
    if not isinstance(record, dict):
        return False
    source = record.get("source")
    evidence = record.get("evidence")
    return (
        record.get("source_id") == STIBNITE_DOJ_SOURCE_ID
        or record.get("source_url") == STIBNITE_DOJ_URL
        or (isinstance(source, dict) and source.get("url") == STIBNITE_DOJ_URL)
        or (
            isinstance(evidence, dict) and any(
                isinstance(evidence.get(key), str) and evidence[key].startswith(f"{STIBNITE_DOJ_SOURCE_ID}/")
                for key in ("previous_archive_path", "current_archive_path")
            )
        )
    )


def _require_original_release_for_event(record: dict[str, Any]) -> None:
    if is_doj_supplemental_record(record):
        raise EventStoreError(
            "DOJ title-index evidence is supplemental; original-release verification is required before "
            "accepting a project event."
        )


def accept_candidate(
    *,
    state_root: Path | str,
    events_root: Path | str,
    archive_root: Path | str,
    canonical_projects_path: Path | str,
    candidate_id: str,
    reviewer: str,
    event_date: dt.date,
    event_type: str,
    direction: str,
    severity: int,
    summary: str,
    why_it_matters: str,
    confidence: str,
    stage_after: str = "",
    score_updates: dict[str, int] | None = None,
    reviewed_at: dt.datetime | None = None,
) -> dict[str, Any]:
    """Accept one candidate into an immutable event and decision record."""

    candidate = load_candidate(state_root, candidate_id)
    _require_original_release_for_event(candidate)
    verify_evidence(candidate, archive_root)
    reviewed = _aware_utc(reviewed_at)
    reviewer = _required_text(reviewer, "reviewer")
    summary = _required_text(summary, "summary")
    why_it_matters = _required_text(why_it_matters, "why_it_matters")
    if event_type not in EVENT_TYPES:
        raise EventStoreError(f"Unsupported event_type {event_type!r}.")
    if direction not in DIRECTIONS:
        raise EventStoreError(f"Unsupported direction {direction!r}.")
    if severity not in {1, 2, 3, 4, 5}:
        raise EventStoreError("Severity must be between 1 and 5.")
    if confidence not in CONFIDENCE_VALUES:
        raise EventStoreError(f"Unsupported confidence {confidence!r}.")
    if stage_after and stage_after not in STAGES:
        raise EventStoreError(f"Unsupported stage_after {stage_after!r}.")
    if event_date > reviewed.date():
        raise EventStoreError("Event date cannot be after the analyst review date.")
    updates = _validate_score_updates(score_updates or {})

    projects = _read_csv(Path(canonical_projects_path))
    project_id = str(candidate["project_id"])
    project = next((row for row in projects if row["project_id"] == project_id), None)
    if project is None:
        raise EventStoreError(f"Candidate project {project_id!r} is not canonical.")
    stage_before = _effective_stage(project_id, project["current_stage"], Path(events_root), event_date)
    event_id = f"event-{_record_hash(candidate_id)[:24]}"
    source = candidate["source"]
    evidence = candidate["evidence"]
    event: dict[str, Any] = {
        "schema_version": EVENT_SCHEMA_VERSION,
        "event_id": event_id,
        "candidate_id": candidate_id,
        "project_id": project_id,
        "event_date": event_date.isoformat(),
        "detected_at": candidate["detected_at"],
        "reviewed_at": _timestamp(reviewed),
        "reviewer": reviewer,
        "event_type": event_type,
        "direction": direction,
        "severity": severity,
        "stage_before": stage_before,
        "stage_after": stage_after,
        "summary": summary,
        "why_it_matters": why_it_matters,
        "source_id": candidate["source_id"],
        "source_url": source["url"],
        "source_tier": _source_tier(str(source["source_type"])),
        "confidence": confidence,
        "score_updates": updates,
        "evidence": evidence,
    }
    decision: dict[str, Any] = {
        "schema_version": DECISION_SCHEMA_VERSION,
        "decision_id": f"decision-{_record_hash(candidate_id)[:24]}",
        "candidate_id": candidate_id,
        "decision": "accepted",
        "event_id": event_id,
        "reviewed_at": _timestamp(reviewed),
        "reviewer": reviewer,
        "reason": "Accepted as a material project event.",
        "evidence_verified": True,
    }
    decision_path = Path(state_root) / "decisions" / f"{candidate_id}.json"
    event_path = Path(events_root) / f"{event_id}.json"
    if decision_path.exists():
        existing_decision = json.loads(decision_path.read_text(encoding="utf-8"))
        if existing_decision.get("decision") != "accepted" or existing_decision.get("event_id") != event_id:
            raise EventStoreError(f"Candidate {candidate_id!r} already has a conflicting decision.")
        existing_event = json.loads(event_path.read_text(encoding="utf-8"))
        _assert_same_event_contract(existing_event, event)
        return existing_event

    _write_immutable_json(event_path, event)
    _write_immutable_json(decision_path, decision)
    return event


def reject_candidate(
    *,
    state_root: Path | str,
    archive_root: Path | str,
    candidate_id: str,
    reviewer: str,
    reason: str,
    reviewed_at: dt.datetime | None = None,
) -> dict[str, Any]:
    """Record an immutable rejection without mutating the candidate."""

    candidate = load_candidate(state_root, candidate_id)
    verify_evidence(candidate, archive_root)
    decision = {
        "schema_version": DECISION_SCHEMA_VERSION,
        "decision_id": f"decision-{_record_hash(candidate_id)[:24]}",
        "candidate_id": candidate_id,
        "decision": "rejected",
        "event_id": "",
        "reviewed_at": _timestamp(_aware_utc(reviewed_at)),
        "reviewer": _required_text(reviewer, "reviewer"),
        "reason": _required_text(reason, "reason"),
        "evidence_verified": True,
    }
    decision_path = Path(state_root) / "decisions" / f"{candidate_id}.json"
    if decision_path.exists():
        existing = json.loads(decision_path.read_text(encoding="utf-8"))
        if existing.get("decision") != "rejected":
            raise EventStoreError(f"Candidate {candidate_id!r} already has a conflicting decision.")
        return existing
    _write_immutable_json(decision_path, decision)
    return decision


def load_events(events_root: Path | str) -> list[dict[str, Any]]:
    """Load all immutable accepted events in deterministic order."""

    root = Path(events_root)
    events: list[dict[str, Any]] = []
    if not root.is_dir():
        return events
    for path in sorted(root.glob("event-*.json")):
        event = json.loads(path.read_text(encoding="utf-8"))
        if event.get("schema_version") != EVENT_SCHEMA_VERSION:
            raise EventStoreError(f"Event {path.name} has an unsupported schema.")
        _require_original_release_for_event(event)
        events.append(event)
    return sorted(events, key=lambda row: (row["event_date"], row["detected_at"], row["event_id"]))


def create_event_snapshot(
    *,
    seed_path: Path | str,
    baseline_snapshot_dir: Path | str,
    registry_path: Path | str,
    events_root: Path | str,
    archive_root: Path | str,
    snapshot_root: Path | str,
    snapshot_date: dt.date,
) -> bool:
    """Apply accepted events and create an immutable event-adjusted snapshot."""

    baseline = Path(baseline_snapshot_dir)
    verify_snapshot(baseline)
    baseline_date = dt.date.fromisoformat(json.loads((baseline / "manifest.json").read_text())["snapshot_date"])
    if snapshot_date <= baseline_date:
        raise EventStoreError("Event snapshot date must be after the baseline snapshot date.")
    universe = normalize_seed(seed_path, as_of_date=snapshot_date)
    events = [
        event
        for event in load_events(events_root)
        if dt.date.fromisoformat(event["event_date"]) <= snapshot_date
    ]
    for event in events:
        _verify_event_evidence(event, archive_root)

    project_rows = [dict(row) for row in universe.tables["projects.csv"]]
    projects = {row["project_id"]: row for row in project_rows}
    events_by_project: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        project_id = event["project_id"]
        if project_id not in projects:
            raise EventStoreError(f"Event project {project_id!r} is not canonical.")
        events_by_project.setdefault(project_id, []).append(event)
        project = projects[project_id]
        if event.get("stage_after"):
            project["current_stage"] = event["stage_after"]
        for field, value in event.get("score_updates", {}).items():
            project[field] = str(value)
        project["overall_priority"] = str(
            calculate_priority_score({field: int(project[field]) for field in SCORE_FIELDS})
        )
        project["last_checked_at"] = snapshot_date.isoformat()
    project_rows = sorted(projects.values(), key=lambda row: row["project_id"])

    triggers: dict[str, list[str]] = {}
    for row in universe.tables["project_watch_triggers.csv"]:
        triggers.setdefault(row["project_id"], []).append(row["trigger"])
    snapshot_rows = _project_snapshot_rows(project_rows, events_by_project, triggers, snapshot_date)
    event_table_rows = [_event_table_row(event) for event in events]
    registry_bytes = Path(registry_path).read_bytes()

    expected: dict[str, bytes] = {
        "normalized/projects.csv": _csv_bytes(TABLE_FIELDS["projects.csv"], project_rows),
        "project_events.csv": _csv_bytes(EVENT_TABLE_FIELDS, event_table_rows),
        "project_snapshots.csv": _csv_bytes(EVENT_SNAPSHOT_FIELDS, snapshot_rows),
        "source_registry.csv": registry_bytes,
    }
    for event in events:
        event_path = Path(events_root) / f"{event['event_id']}.json"
        expected[f"events/{event_path.name}"] = event_path.read_bytes()

    target = Path(snapshot_root) / snapshot_date.isoformat()
    manifest_path = target / "manifest.json"
    if manifest_path.exists():
        verify_event_snapshot(target, baseline_snapshot_dir=baseline, archive_root=archive_root)
        mismatches = [name for name, payload in expected.items() if not _matches(target / name, payload)]
        if mismatches:
            raise SnapshotIntegrityError(f"Existing event snapshot differs: {mismatches}.")
        return False
    if target.exists() and any(path.is_file() for path in target.rglob("*")):
        raise SnapshotIntegrityError(f"Snapshot directory already contains unmanifested files: {target}.")

    for relative, payload in expected.items():
        _write_immutable_bytes(target / relative, payload)
    baseline_manifest_bytes = (baseline / "manifest.json").read_bytes()
    files = [
        {
            "path": relative,
            "sha256": _sha256(payload),
            "rows": _row_count(relative, project_rows, event_table_rows, snapshot_rows),
        }
        for relative, payload in sorted(expected.items())
    ]
    manifest = {
        "schema_version": EVENT_SNAPSHOT_SCHEMA_VERSION,
        "snapshot_date": snapshot_date.isoformat(),
        "created_at": _timestamp(dt.datetime.now(dt.UTC)),
        "baseline": {
            "snapshot_date": baseline_date.isoformat(),
            "manifest_sha256": _sha256(baseline_manifest_bytes),
        },
        "events_applied": [event["event_id"] for event in events],
        "project_count": len(project_rows),
        "files": files,
    }
    manifest_bytes = _json_bytes(manifest)
    _write_immutable_bytes(manifest_path, manifest_bytes)
    _write_immutable_bytes(
        target / "manifest.sha256",
        f"{_sha256(manifest_bytes)}  manifest.json\n".encode("ascii"),
    )
    verify_event_snapshot(target, baseline_snapshot_dir=baseline, archive_root=archive_root)
    return True


def verify_event_snapshot(
    snapshot_dir: Path | str,
    *,
    baseline_snapshot_dir: Path | str,
    archive_root: Path | str,
) -> dict[str, Any]:
    """Verify the event snapshot, embedded events, baseline, and evidence links."""

    snapshot = Path(snapshot_dir)
    manifest_path = snapshot / "manifest.json"
    checksum_path = snapshot / "manifest.sha256"
    if not manifest_path.is_file() or not checksum_path.is_file():
        raise SnapshotIntegrityError("Event snapshot is missing its manifest or checksum.")
    manifest_bytes = manifest_path.read_bytes()
    if checksum_path.read_text(encoding="ascii").split()[0] != _sha256(manifest_bytes):
        raise SnapshotIntegrityError("Event snapshot manifest checksum failed.")
    manifest = json.loads(manifest_bytes)
    if manifest.get("schema_version") != EVENT_SNAPSHOT_SCHEMA_VERSION:
        raise SnapshotIntegrityError("Unsupported event snapshot schema.")
    baseline_manifest = Path(baseline_snapshot_dir) / "manifest.json"
    if _sha256(baseline_manifest.read_bytes()) != manifest["baseline"]["manifest_sha256"]:
        raise SnapshotIntegrityError("Event snapshot baseline binding failed.")
    for record in manifest["files"]:
        path = snapshot / record["path"]
        if not path.is_file() or _sha256(path.read_bytes()) != record["sha256"]:
            raise SnapshotIntegrityError(f"Event snapshot file checksum failed: {record['path']}.")

    events = []
    for event_id in manifest["events_applied"]:
        event_path = snapshot / "events" / f"{event_id}.json"
        event = json.loads(event_path.read_text(encoding="utf-8"))
        if event.get("event_id") != event_id or event.get("schema_version") != EVENT_SCHEMA_VERSION:
            raise SnapshotIntegrityError(f"Embedded event is invalid: {event_id}.")
        _verify_event_evidence(event, archive_root)
        events.append(event)
    expected_events = [_event_table_row(event) for event in events]
    if not _matches(snapshot / "project_events.csv", _csv_bytes(EVENT_TABLE_FIELDS, expected_events)):
        raise SnapshotIntegrityError("Event snapshot project_events.csv is inconsistent.")

    projects = _read_csv(snapshot / "normalized" / "projects.csv")
    triggers = _baseline_triggers(Path(baseline_snapshot_dir))
    events_by_project: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        events_by_project.setdefault(event["project_id"], []).append(event)
    date_value = dt.date.fromisoformat(manifest["snapshot_date"])
    expected_snapshots = _project_snapshot_rows(projects, events_by_project, triggers, date_value)
    if not _matches(snapshot / "project_snapshots.csv", _csv_bytes(EVENT_SNAPSHOT_FIELDS, expected_snapshots)):
        raise SnapshotIntegrityError("Event snapshot project_snapshots.csv is inconsistent.")
    return {
        "status": "verified",
        "snapshot_date": manifest["snapshot_date"],
        "projects": len(projects),
        "events": len(events),
    }


def _project_snapshot_rows(
    projects: list[dict[str, str]],
    events_by_project: dict[str, list[dict[str, Any]]],
    triggers: dict[str, list[str]],
    snapshot_date: dt.date,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for project in sorted(projects, key=lambda row: row["project_id"]):
        project_id = project["project_id"]
        project_events = sorted(
            events_by_project.get(project_id, []),
            key=lambda row: (row["event_date"], row["detected_at"], row["event_id"]),
        )
        latest_event_id = project_events[-1]["event_id"] if project_events else ""
        scores = {field: int(project[field]) for field in (*SCORE_FIELDS, "overall_priority")}
        hash_payload = {
            "project": project,
            "event_ids": [event["event_id"] for event in project_events],
            "latest_event_id": latest_event_id,
        }
        rows.append(
            {
                "snapshot_id": f"{snapshot_date.isoformat()}:{project_id}",
                "snapshot_date": snapshot_date.isoformat(),
                "project_id": project_id,
                "stage": project["current_stage"],
                "scores_json": _canonical_json(scores),
                "known_bottlenecks_json": _canonical_json(triggers.get(project_id, [])),
                "latest_event_id": latest_event_id,
                "row_hash": _sha256(_canonical_json(hash_payload).encode("utf-8")),
            }
        )
    return rows


def _event_table_row(event: dict[str, Any]) -> dict[str, str]:
    evidence = event["evidence"]
    return {
        "event_id": event["event_id"],
        "candidate_id": event["candidate_id"],
        "project_id": event["project_id"],
        "event_date": event["event_date"],
        "detected_at": event["detected_at"],
        "event_type": event["event_type"],
        "direction": event["direction"],
        "severity": str(event["severity"]),
        "stage_before": event["stage_before"],
        "stage_after": event["stage_after"],
        "summary": event["summary"],
        "why_it_matters": event["why_it_matters"],
        "source_url": event["source_url"],
        "source_tier": event["source_tier"],
        "confidence": event["confidence"],
        "current_archive_path": evidence["current_archive_path"],
        "current_content_sha256": evidence["current_content_sha256"],
    }


def _effective_stage(project_id: str, baseline_stage: str, events_root: Path, event_date: dt.date) -> str:
    stage = baseline_stage
    for event in load_events(events_root):
        if event["project_id"] != project_id or dt.date.fromisoformat(event["event_date"]) > event_date:
            continue
        if event.get("stage_after"):
            stage = event["stage_after"]
    return stage


def _assert_same_event_contract(existing: dict[str, Any], proposed: dict[str, Any]) -> None:
    fields = (
        "candidate_id",
        "project_id",
        "event_date",
        "event_type",
        "direction",
        "severity",
        "stage_after",
        "summary",
        "why_it_matters",
        "confidence",
        "score_updates",
    )
    conflicts = [field for field in fields if existing.get(field) != proposed.get(field)]
    if conflicts:
        raise EventStoreError(f"Candidate was already accepted with different values: {conflicts}.")


def _validate_score_updates(updates: dict[str, int]) -> dict[str, int]:
    unknown = sorted(set(updates) - set(SCORE_FIELDS))
    if unknown:
        raise EventStoreError(f"Unsupported score updates: {unknown}.")
    validated: dict[str, int] = {}
    for field, value in updates.items():
        if not isinstance(value, int) or value not in {1, 2, 3, 4, 5}:
            raise EventStoreError(f"Score {field!r} must be an integer from 1 to 5.")
        validated[field] = value
    return dict(sorted(validated.items()))


def _source_tier(source_type: str) -> str:
    if source_type in {"federal_dashboard", "agency_page", "permit_page"}:
        return "government"
    if source_type in {"company_project_page", "company_newsroom"}:
        return "company"
    if source_type == "technical_report":
        return "technical_report"
    if source_type == "filing_feed":
        return "filing"
    return "local_press"


def _verify_event_evidence(event: dict[str, Any], archive_root: Path | str) -> None:
    _require_original_release_for_event(event)
    candidate_shape = {"evidence": event["evidence"]}
    try:
        verify_evidence(candidate_shape, archive_root)
    except MonitoringError as exc:
        raise EventStoreError(f"Event {event['event_id']} evidence failed verification: {exc}") from exc


def _baseline_triggers(baseline_snapshot_dir: Path) -> dict[str, list[str]]:
    rows = _read_csv(baseline_snapshot_dir / "normalized" / "project_watch_triggers.csv")
    triggers: dict[str, list[str]] = {}
    for row in rows:
        triggers.setdefault(row["project_id"], []).append(row["trigger"])
    return triggers


def _row_count(
    relative: str,
    projects: list[dict[str, str]],
    events: list[dict[str, str]],
    snapshots: list[dict[str, str]],
) -> int | None:
    if relative == "normalized/projects.csv":
        return len(projects)
    if relative == "project_events.csv":
        return len(events)
    if relative == "project_snapshots.csv":
        return len(snapshots)
    return None


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _csv_bytes(fieldnames: tuple[str, ...], rows: list[dict[str, str]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator="\n", extrasaction="raise")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _write_immutable_json(path: Path, payload: dict[str, Any]) -> None:
    _write_immutable_bytes(path, _json_bytes(payload))


def _write_immutable_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as handle:
            handle.write(payload)
    except FileExistsError:
        if path.read_bytes() != payload:
            raise EventStoreError(f"Immutable file differs from proposed content: {path}.")


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _matches(path: Path, payload: bytes) -> bool:
    return path.is_file() and path.read_bytes() == payload


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _record_hash(*parts: str) -> str:
    return _sha256("\x1f".join(parts).encode("utf-8"))


def _required_text(value: str, field: str) -> str:
    cleaned = " ".join(value.strip().split())
    if not cleaned:
        raise EventStoreError(f"{field} is required.")
    return cleaned


def _aware_utc(value: dt.datetime | None) -> dt.datetime:
    resolved = value or dt.datetime.now(dt.UTC)
    if resolved.tzinfo is None:
        raise EventStoreError("Timestamps must be timezone-aware.")
    return resolved.astimezone(dt.UTC).replace(microsecond=0)


def _timestamp(value: dt.datetime) -> str:
    return _aware_utc(value).isoformat().replace("+00:00", "Z")
