"""Checksum-verified, transactional analyst review workflow."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.ingestion.models import CandidateEvent, Source, SourceFetch, SourceMonitor
from apps.projects.models import Project
from critical_minerals_radar import monitoring as m
from critical_minerals_radar.monitoring import semantic_content
from critical_minerals_radar.normalization import calculate_priority_score

from ..models import CandidateDecision, ProjectEvent, ProjectSnapshot, SnapshotBatch

SCORE_FIELDS = (
    "strategic_importance",
    "project_maturity",
    "momentum",
    "capital_strength",
    "bottleneck_impact",
)


class ReviewWorkflowError(RuntimeError):
    """Base failure for analyst review operations."""


class EvidenceIntegrityError(ReviewWorkflowError):
    """Raised when candidate evidence is missing, inconsistent, or altered."""


class ReviewConflict(ReviewWorkflowError):
    """Raised when a candidate or snapshot batch has already been finalized."""


@dataclass(frozen=True)
class EvidenceDocument:
    fetch: SourceFetch
    path: Path
    body: bytes
    semantic_text: str


@dataclass(frozen=True)
class EvidenceComparison:
    previous: EvidenceDocument
    current: EvidenceDocument
    diff_lines: list[dict[str, str]]
    added_lines: int
    removed_lines: int
    truncated: bool


def compare_candidate_evidence(candidate: CandidateEvent, *, max_diff_lines: int = 500) -> EvidenceComparison:
    """Verify both archived responses and build an escaped, line-oriented semantic diff."""

    _validate_candidate_links(candidate)
    previous = _load_evidence_document(candidate.previous_fetch)
    current = _load_evidence_document(candidate.current_fetch)
    if previous.fetch.semantic_sha256 == current.fetch.semantic_sha256:
        raise EvidenceIntegrityError("The candidate does not contain a semantic source change.")

    _verify_candidate_evidence_map(candidate)

    raw_lines = list(
        difflib.unified_diff(
            previous.semantic_text.splitlines(),
            current.semantic_text.splitlines(),
            fromfile=f"previous/{previous.fetch.fetch_id}",
            tofile=f"current/{current.fetch.fetch_id}",
            lineterm="",
            n=2,
        )
    )
    rendered: list[dict[str, str]] = []
    added = 0
    removed = 0
    for line in raw_lines:
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("@@"):
            kind, text = "range", line
        elif line.startswith("+"):
            kind, text = "added", line[1:]
            added += 1
        elif line.startswith("-"):
            kind, text = "removed", line[1:]
            removed += 1
        else:
            kind, text = "context", line[1:] if line.startswith(" ") else line
        rendered.append({"kind": kind, "text": text})
    truncated = len(rendered) > max_diff_lines
    return EvidenceComparison(
        previous=previous,
        current=current,
        diff_lines=rendered[:max_diff_lines],
        added_lines=added,
        removed_lines=removed,
        truncated=truncated,
    )


def accept_candidate_review(
    *,
    candidate_id: str,
    reviewer: str,
    event_date: date,
    event_type: str,
    direction: str,
    severity: int,
    summary: str,
    why_it_matters: str,
    confidence: str,
    stage_after: str = "",
    score_updates: dict[str, int] | None = None,
    reviewed_at: datetime | None = None,
    snapshot_date: date | None = None,
) -> ProjectEvent:
    """Accept one candidate and atomically capture the resulting universe state."""

    reviewed = reviewed_at or timezone.now()
    if timezone.is_naive(reviewed):
        raise ReviewWorkflowError("The review timestamp must be timezone-aware.")
    review_date = timezone.localdate(reviewed)
    effective_snapshot_date = snapshot_date or review_date
    cleaned_reviewer = " ".join(reviewer.split())
    cleaned_summary = " ".join(summary.split())
    cleaned_why = " ".join(why_it_matters.split())
    if not cleaned_reviewer or not cleaned_summary or not cleaned_why:
        raise ReviewWorkflowError("Reviewer, summary, and why it matters are required.")
    if event_date > review_date:
        raise ReviewWorkflowError("The event date cannot be after the review date.")
    if effective_snapshot_date < event_date or effective_snapshot_date > review_date:
        raise ReviewWorkflowError("The snapshot date must be between the event date and review date.")
    if event_type not in ProjectEvent.EventType.values:
        raise ReviewWorkflowError("Unsupported event type.")
    if direction not in ProjectEvent.Direction.values:
        raise ReviewWorkflowError("Unsupported event direction.")
    if severity not in {1, 2, 3, 4, 5}:
        raise ReviewWorkflowError("Severity must be between 1 and 5.")
    if confidence not in Project.Confidence.values:
        raise ReviewWorkflowError("Unsupported confidence value.")
    if stage_after and stage_after not in Project.Stage.values:
        raise ReviewWorkflowError("Unsupported project stage.")
    updates = _validate_score_updates(score_updates or {})

    try:
        with transaction.atomic():
            candidate = (
                CandidateEvent.objects.select_for_update()
                .select_related("project", "source", "previous_fetch", "current_fetch")
                .get(candidate_id=candidate_id)
            )
            if CandidateDecision.objects.filter(candidate=candidate).exists():
                raise ReviewConflict("This candidate already has an analyst decision.")
            if candidate.detected_at > reviewed:
                raise ReviewWorkflowError("The candidate detection time cannot be after the review time.")
            if _is_doj_candidate(candidate):
                raise EvidenceIntegrityError(
                    "DOJ title-index evidence is supplemental; original-release verification is required before "
                    "accepting a project event."
                )
            comparison = compare_candidate_evidence(candidate)
            project = Project.objects.select_for_update().get(project_id=candidate.project_id)
            stage_before = project.current_stage
            event_id = _stable_id("event", candidate.candidate_id)

            event_record = {
                "schema_version": "critical-minerals-radar.project-event.v1",
                "event_id": event_id,
                "candidate_id": candidate.candidate_id,
                "project_id": project.project_id,
                "source_id": candidate.source_id,
                "event_date": event_date.isoformat(),
                "detected_at": _timestamp(candidate.detected_at),
                "reviewed_at": _timestamp(reviewed),
                "reviewer": cleaned_reviewer,
                "event_type": event_type,
                "direction": direction,
                "severity": severity,
                "stage_before": stage_before,
                "stage_after": stage_after,
                "summary": cleaned_summary,
                "why_it_matters": cleaned_why,
                "source_url": candidate.source.url,
                "source_tier": _source_tier(candidate.source),
                "confidence": confidence,
                "score_updates": updates,
                "evidence": candidate.evidence,
            }
            event = ProjectEvent.objects.create(
                event_id=event_id,
                candidate=candidate,
                project=project,
                source=candidate.source,
                event_date=event_date,
                detected_at=candidate.detected_at,
                reviewed_at=reviewed,
                reviewer=cleaned_reviewer,
                event_type=event_type,
                direction=direction,
                severity=severity,
                stage_before=stage_before,
                stage_after=stage_after,
                summary=cleaned_summary,
                why_it_matters=cleaned_why,
                source_url=candidate.source.url,
                source_tier=event_record["source_tier"],
                confidence=confidence,
                score_updates=updates,
                evidence=candidate.evidence,
                raw_record=event_record,
            )

            for field, value in updates.items():
                setattr(project, field, value)
            if stage_after:
                project.current_stage = stage_after
                project.stage_confidence = confidence
            scores = {field: getattr(project, field) for field in SCORE_FIELDS}
            project.overall_priority = calculate_priority_score(scores)
            project.last_checked_at = effective_snapshot_date
            project_update_fields = [*updates.keys(), "overall_priority", "last_checked_at", "updated_at"]
            if stage_after:
                project_update_fields.extend(["current_stage", "stage_confidence"])
            project.save(
                update_fields=project_update_fields
            )

            decision_id = _stable_id("decision", candidate.candidate_id)
            decision_record = {
                "schema_version": "critical-minerals-radar.candidate-decision.v1",
                "decision_id": decision_id,
                "candidate_id": candidate.candidate_id,
                "decision": CandidateDecision.Decision.ACCEPTED,
                "event_id": event.event_id,
                "reviewed_at": _timestamp(reviewed),
                "reviewer": cleaned_reviewer,
                "reason": "Accepted as a material project event.",
                "evidence_verified": True,
                "snapshot_date": effective_snapshot_date.isoformat(),
                "evidence_diff": {
                    "added_lines": comparison.added_lines,
                    "removed_lines": comparison.removed_lines,
                },
            }
            CandidateDecision.objects.create(
                decision_id=decision_id,
                candidate=candidate,
                decision=CandidateDecision.Decision.ACCEPTED,
                event=event,
                reviewed_at=reviewed,
                reviewer=cleaned_reviewer,
                reason=decision_record["reason"],
                evidence_verified=True,
                raw_record=decision_record,
            )
            _create_snapshot_batch(event=event, snapshot_date=effective_snapshot_date)
            return event
    except CandidateEvent.DoesNotExist as exc:
        raise ReviewWorkflowError("Candidate not found.") from exc
    except IntegrityError as exc:
        raise ReviewConflict("The review conflicted with another completed operation.") from exc


def reject_candidate_review(
    *,
    candidate_id: str,
    reviewer: str,
    reason: str,
    reviewed_at: datetime | None = None,
) -> CandidateDecision:
    """Reject one candidate after verifying the evidence it references."""

    reviewed = reviewed_at or timezone.now()
    if timezone.is_naive(reviewed):
        raise ReviewWorkflowError("The review timestamp must be timezone-aware.")
    cleaned_reviewer = " ".join(reviewer.split())
    cleaned_reason = " ".join(reason.split())
    if not cleaned_reviewer or not cleaned_reason:
        raise ReviewWorkflowError("Reviewer and rejection reason are required.")
    try:
        with transaction.atomic():
            candidate = (
                CandidateEvent.objects.select_for_update()
                .select_related("project", "source", "previous_fetch", "current_fetch")
                .get(candidate_id=candidate_id)
            )
            if CandidateDecision.objects.filter(candidate=candidate).exists():
                raise ReviewConflict("This candidate already has an analyst decision.")
            if candidate.detected_at > reviewed:
                raise ReviewWorkflowError("The candidate detection time cannot be after the review time.")
            comparison = compare_candidate_evidence(candidate)
            decision_id = _stable_id("decision", candidate.candidate_id)
            record = {
                "schema_version": "critical-minerals-radar.candidate-decision.v1",
                "decision_id": decision_id,
                "candidate_id": candidate.candidate_id,
                "decision": CandidateDecision.Decision.REJECTED,
                "event_id": "",
                "reviewed_at": _timestamp(reviewed),
                "reviewer": cleaned_reviewer,
                "reason": cleaned_reason,
                "evidence_verified": True,
                "evidence_diff": {
                    "added_lines": comparison.added_lines,
                    "removed_lines": comparison.removed_lines,
                },
            }
            return CandidateDecision.objects.create(
                decision_id=decision_id,
                candidate=candidate,
                decision=CandidateDecision.Decision.REJECTED,
                event=None,
                reviewed_at=reviewed,
                reviewer=cleaned_reviewer,
                reason=cleaned_reason,
                evidence_verified=True,
                raw_record=record,
            )
    except CandidateEvent.DoesNotExist as exc:
        raise ReviewWorkflowError("Candidate not found.") from exc
    except IntegrityError as exc:
        raise ReviewConflict("The review conflicted with another completed operation.") from exc


def evidence_archive_document(candidate: CandidateEvent, version: str) -> EvidenceDocument:
    """Resolve and verify one exact response for an authenticated download."""

    if version not in {"previous", "current"}:
        raise EvidenceIntegrityError("Unknown evidence version.")
    _validate_candidate_links(candidate)
    if _is_doj_candidate(candidate):
        _verify_candidate_evidence_map(candidate)
    fetch = candidate.previous_fetch if version == "previous" else candidate.current_fetch
    return _load_evidence_document(fetch)


def _create_snapshot_batch(*, event: ProjectEvent, snapshot_date: date) -> SnapshotBatch:
    projects = list(
        Project.objects.order_by("project_id").prefetch_related("watch_triggers", "signals", "events")
    )
    rows: list[dict[str, Any]] = []
    for project in projects:
        signals = [signal for signal in project.signals.all() if signal.signal_date <= snapshot_date]
        events = [project_event for project_event in project.events.all() if project_event.event_date <= snapshot_date]
        latest_signal = max(signals, key=lambda signal: (signal.signal_date, signal.signal_id), default=None)
        latest_event = max(
            events,
            key=lambda project_event: (
                project_event.event_date,
                project_event.reviewed_at,
                project_event.event_id,
            ),
            default=None,
        )
        scores = {
            **{field: getattr(project, field) for field in SCORE_FIELDS},
            "overall_priority": project.overall_priority,
        }
        bottlenecks = [trigger.trigger for trigger in project.watch_triggers.all()]
        state = {
            "project_id": project.project_id,
            "snapshot_date": snapshot_date.isoformat(),
            "stage": project.current_stage,
            "scores": scores,
            "known_bottlenecks": bottlenecks,
            "latest_signal_id": latest_signal.signal_id if latest_signal else "",
            "latest_event_id": latest_event.event_id if latest_event else "",
        }
        rows.append(
            {
                "project": project,
                "latest_signal": latest_signal,
                "latest_event": latest_event,
                "scores": scores,
                "bottlenecks": bottlenecks,
                "row_hash": _sha256(_canonical_json(state).encode("utf-8")),
            }
        )

    manifest = {
        "schema_version": SnapshotBatch.SCHEMA_VERSION,
        "snapshot_date": snapshot_date.isoformat(),
        "trigger_event_id": event.event_id,
        "rows": [
            {"project_id": row["project"].project_id, "row_hash": row["row_hash"]}
            for row in rows
        ],
    }
    manifest_sha256 = _sha256(_canonical_json(manifest).encode("utf-8"))
    batch = SnapshotBatch.objects.create(
        batch_id=f"review:{snapshot_date.isoformat()}:{event.event_id}",
        snapshot_date=snapshot_date,
        trigger_event=event,
        project_count=len(rows),
        manifest_sha256=manifest_sha256,
    )
    ProjectSnapshot.objects.bulk_create(
        [
            ProjectSnapshot(
                snapshot_id=f"{batch.batch_id}:{row['project'].project_id}",
                snapshot_date=snapshot_date,
                project=row["project"],
                batch=batch,
                origin=ProjectSnapshot.Origin.ANALYST_REVIEW,
                stage=row["project"].current_stage,
                scores=row["scores"],
                known_bottlenecks=row["bottlenecks"],
                latest_signal=row["latest_signal"],
                latest_event=row["latest_event"],
                row_hash=row["row_hash"],
                source_snapshot_path=f"django://snapshot-batches/{batch.batch_id}",
                source_manifest_sha256=manifest_sha256,
            )
            for row in rows
        ]
    )
    return batch


def _verify_candidate_evidence_map(candidate: CandidateEvent) -> None:
    previous, current = candidate.previous_fetch, candidate.current_fetch
    expected = {
        "previous_fetch_id": previous.fetch_id,
        "previous_archive_path": previous.archive_path,
        "previous_content_sha256": previous.content_sha256,
        "previous_semantic_sha256": previous.semantic_sha256,
        "current_fetch_id": current.fetch_id,
        "current_archive_path": current.archive_path,
        "current_content_sha256": current.content_sha256,
        "current_semantic_sha256": current.semantic_sha256,
    }
    if not isinstance(candidate.evidence, dict):
        raise EvidenceIntegrityError("Candidate evidence metadata is invalid.")
    conflicts = [key for key, value in expected.items() if candidate.evidence.get(key) != value]
    if conflicts:
        raise EvidenceIntegrityError(f"Candidate evidence metadata conflicts with its fetch records: {conflicts}")



def _is_doj_candidate(candidate: CandidateEvent) -> bool:
    source_record = candidate.source_record if isinstance(candidate.source_record, dict) else {}
    evidence = candidate.evidence if isinstance(candidate.evidence, dict) else {}
    return (
        source_record.get("url") == m.STIBNITE_DOJ_URL
        or any(
            isinstance(evidence.get(key), str) and evidence[key].startswith(f"{m.STIBNITE_DOJ_SOURCE_ID}/")
            for key in ("previous_archive_path", "current_archive_path")
        )
        or candidate.source_id == m.STIBNITE_DOJ_SOURCE_ID
        or candidate.source.url == m.STIBNITE_DOJ_URL
        or _is_doj_fetch(candidate.previous_fetch)
        or _is_doj_fetch(candidate.current_fetch)
    )


def _validate_candidate_links(candidate: CandidateEvent) -> None:
    fetches = (candidate.previous_fetch, candidate.current_fetch)
    if any(fetch.source_id != candidate.source_id for fetch in fetches):
        raise EvidenceIntegrityError("Candidate source does not match both evidence records.")
    if any(fetch.project_id != candidate.project_id for fetch in fetches):
        raise EvidenceIntegrityError("Candidate project does not match both evidence records.")
    if any(fetch.status != SourceFetch.Status.SUCCESS for fetch in fetches):
        raise EvidenceIntegrityError("Candidate evidence must reference successful source observations.")
    if candidate.current_fetch.previous_fetch_id != candidate.previous_fetch_id:
        raise EvidenceIntegrityError("Candidate evidence is not a contiguous source transition.")
    if _is_doj_candidate(candidate):
        source = candidate.source
        if (
            not all(_is_doj_fetch(fetch) for fetch in fetches)
            or candidate.source_id != m.STIBNITE_DOJ_SOURCE_ID
            or candidate.source_record != {
                "url": source.url, "owner": source.owner,
                "source_type": source.source_type, "reliability": source.reliability,
            }
            or candidate.current_fetch.previous_semantic_sha256 != candidate.previous_fetch.semantic_sha256
            or candidate.current_fetch.fetched_at < candidate.previous_fetch.fetched_at
            or candidate.detected_at != candidate.current_fetch.fetched_at
        ):
            raise EvidenceIntegrityError("DOJ candidate source transition held.")


def load_doj_review_evidence(
    source: m.SourceDefinition, raw: dict[str, Any], database: dict[str, Any], archive: Path,
) -> tuple[bytes, str]:
    """Verify original document receipt and database projection; never retrieve a source."""
    if (
        not m._stibnite_doj_identity(source) or not source.active
        or type(source.reliability) is not int or not 1 <= source.reliability <= 5
    ):
        raise m.MonitoringError("DOJ review source not active and bound.")
    if not isinstance(raw, dict) or raw.get("schema_version") != m.FETCH_SCHEMA_VERSION:
        raise m.MonitoringError("DOJ original receipt schema held.")
    expected_fields = (
        "fetch_id", "source_id", "project_id", "status", "requested_url", "final_url",
        "http_status", "content_type", "content_length", "content_sha256",
        "semantic_sha256", "semantic_character_count", "archive_path",
        "previous_fetch_id", "previous_semantic_sha256", "exact_content_changed", "change_kind",
    )
    if any(
        key not in raw or key not in database or type(raw[key]) is not type(database[key])
        or raw[key] != database[key] for key in expected_fields
    ):
        raise m.MonitoringError("DOJ receipt and database projection disagree.")
    timestamp = database.get("fetched_at")
    if (
        not isinstance(timestamp, datetime) or timestamp.tzinfo is None
        or timestamp.microsecond != 0 or m._timestamp(timestamp) != raw.get("fetched_at")
    ):
        raise m.MonitoringError("DOJ review acquisition timestamp held.")
    content_sha = raw["content_sha256"]
    content_type = raw["content_type"]
    if (
        raw["source_id"] != source.source_id or raw["project_id"] != source.project_id
        or raw["status"] != "success"
        or raw["requested_url"] != source.url or raw["final_url"] != source.url
        or type(raw["http_status"]) is not int or raw["http_status"] != 200
        or type(raw.get("redirect_count")) is not int or raw["redirect_count"] != 0
        or not isinstance(content_type, str)
        or content_type.partition(";")[0].strip().casefold() != "application/json"
        or type(raw["content_length"]) is not int
        or not 1 <= raw["content_length"] <= m.STIBNITE_DOJ_MAX_BYTES
        or type(raw["semantic_character_count"]) is not int or raw["semantic_character_count"] < 1
        or not isinstance(content_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", content_sha)
    ):
        raise m.MonitoringError("DOJ review identity held.")
    expected_id = f"fetch-{m._record_hash(source.source_id, raw['fetched_at'], content_sha)[:24]}"
    if raw["fetch_id"] != expected_id or raw["archive_path"] != f"{source.source_id}/{content_sha}.json":
        raise m.MonitoringError("DOJ review receipt binding held.")
    body = m._read_doj_archive(archive, content_sha, expected_length=raw["content_length"])
    semantic = m.semantic_content(body, content_type, source_id=source.source_id, fetched_at=timestamp)
    if (
        m._sha256(semantic.encode("utf-8")) != raw["semantic_sha256"]
        or len(semantic) != raw["semantic_character_count"]
    ):
        raise m.MonitoringError("DOJ review semantic checksum held.")
    return body, semantic


def _is_doj_fetch(fetch: SourceFetch) -> bool:
    raw = fetch.raw_record if isinstance(fetch.raw_record, dict) else {}
    return (
        fetch.source_id == m.STIBNITE_DOJ_SOURCE_ID
        or fetch.source.url == m.STIBNITE_DOJ_URL
        or fetch.requested_url == m.STIBNITE_DOJ_URL
        or fetch.final_url == m.STIBNITE_DOJ_URL
        or fetch.archive_path.startswith(f"{m.STIBNITE_DOJ_SOURCE_ID}/")
        or raw.get("source_id") == m.STIBNITE_DOJ_SOURCE_ID
        or raw.get("requested_url") == m.STIBNITE_DOJ_URL
        or raw.get("final_url") == m.STIBNITE_DOJ_URL
        or (
            isinstance(raw.get("archive_path"), str)
            and raw["archive_path"].startswith(f"{m.STIBNITE_DOJ_SOURCE_ID}/")
        )
    )


def _load_doj_evidence_document(fetch: SourceFetch) -> EvidenceDocument:
    try:
        monitor = fetch.source.monitor
        source = m.SourceDefinition(
            fetch.source_id, monitor.project_id, fetch.source.source_type,
            fetch.source.owner, fetch.source.url, monitor.refresh_cadence, monitor.parser_strategy,
            fetch.source.reliability, monitor.active,
        )
        fields = (
            "fetch_id", "source_id", "project_id", "status", "requested_url", "final_url",
            "http_status", "content_type", "content_length", "content_sha256",
            "semantic_sha256", "semantic_character_count", "archive_path",
            "previous_semantic_sha256", "exact_content_changed", "change_kind", "fetched_at",
        )
        database = {key: getattr(fetch, key) for key in fields}
        database["previous_fetch_id"] = fetch.previous_fetch_id or ""
        root = Path(settings.RADAR_ARCHIVE_ROOT)
        body, semantic = load_doj_review_evidence(source, fetch.raw_record, database, root)
        return EvidenceDocument(fetch=fetch, path=root / fetch.archive_path, body=body, semantic_text=semantic)
    except (SourceMonitor.DoesNotExist, m.MonitoringError, ValueError, TypeError, OverflowError) as exc:
        raise EvidenceIntegrityError(f"DOJ evidence identity or checksum held for {fetch.fetch_id}.") from exc


def _load_evidence_document(fetch: SourceFetch) -> EvidenceDocument:
    if _is_doj_fetch(fetch):
        return _load_doj_evidence_document(fetch)
    archive_root = Path(settings.RADAR_ARCHIVE_ROOT).resolve()
    path = (archive_root / fetch.archive_path).resolve()
    if not path.is_relative_to(archive_root) or not path.is_file():
        raise EvidenceIntegrityError(f"Archived response is missing for {fetch.fetch_id}.")
    body = path.read_bytes()
    if _sha256(body) != fetch.content_sha256:
        raise EvidenceIntegrityError(f"Archived response checksum failed for {fetch.fetch_id}.")
    visible_text = semantic_content(body, fetch.content_type)
    if _sha256(visible_text.encode("utf-8")) != fetch.semantic_sha256:
        raise EvidenceIntegrityError(f"Semantic response checksum failed for {fetch.fetch_id}.")
    return EvidenceDocument(fetch=fetch, path=path, body=body, semantic_text=visible_text)


def _validate_score_updates(score_updates: dict[str, int]) -> dict[str, int]:
    unsupported = sorted(set(score_updates) - set(SCORE_FIELDS))
    if unsupported:
        raise ReviewWorkflowError(f"Unsupported score fields: {unsupported}")
    updates: dict[str, int] = {}
    for field, value in score_updates.items():
        if not isinstance(value, int) or isinstance(value, bool) or value not in {1, 2, 3, 4, 5}:
            raise ReviewWorkflowError(f"{field} must be an integer between 1 and 5.")
        updates[field] = value
    return updates


def _source_tier(source: Source) -> str:
    if source.source_type in {
        Source.SourceType.FEDERAL_DASHBOARD,
        Source.SourceType.AGENCY_PAGE,
        Source.SourceType.PERMIT_PAGE,
    }:
        return ProjectEvent.SourceTier.GOVERNMENT
    if source.source_type in {
        Source.SourceType.COMPANY_PROJECT_PAGE,
        Source.SourceType.COMPANY_NEWSROOM,
    }:
        return ProjectEvent.SourceTier.COMPANY
    if source.source_type == Source.SourceType.TECHNICAL_REPORT:
        return ProjectEvent.SourceTier.TECHNICAL_REPORT
    if source.source_type == Source.SourceType.FILING_FEED:
        return ProjectEvent.SourceTier.FILING
    return ProjectEvent.SourceTier.LOCAL_PRESS


def _stable_id(prefix: str, candidate_id: str) -> str:
    return f"{prefix}-{_sha256(candidate_id.encode('utf-8'))[:24]}"


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()
