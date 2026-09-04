from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.events.models import CandidateDecision, ProjectEvent, ProjectSnapshot, SnapshotBatch
from apps.events.services.review import (
    EvidenceIntegrityError,
    ReviewConflict,
    accept_candidate_review,
    compare_candidate_evidence,
    reject_candidate_review,
)
from apps.ingestion.models import CandidateEvent, Source, SourceFetch
from apps.projects.models import Project
from critical_minerals_radar.monitoring import semantic_content


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


@pytest.fixture
def review_candidate(db, settings, tmp_path):
    settings.BASE_DIR = tmp_path
    settings.RADAR_ARCHIVE_ROOT = tmp_path / "artifacts/source_archive"
    project = Project.objects.create(
        project_id="review-project",
        project_name="Review Project",
        operator="Radar Minerals",
        asset_type=Project.AssetType.INTEGRATED,
        country=Project.Country.US,
        region="Nevada",
        current_stage=Project.Stage.FINANCING,
        stage_confidence=Project.Confidence.MEDIUM,
        strategic_importance=5,
        project_maturity=3,
        momentum=3,
        capital_strength=2,
        bottleneck_impact=4,
        overall_priority=69,
        last_checked_at=date(2026, 8, 31),
    )
    source = Source.objects.create(
        source_id="src-review000000001",
        url="https://example.test/review-project",
        source_type=Source.SourceType.AGENCY_PAGE,
        owner="Example Agency",
        reliability=5,
    )
    previous_body = b"<html><body><main>Construction remains pending financing.</main></body></html>"
    current_body = b"<html><body><main>Early construction started after financing closed.</main></body></html>"
    archive_root = tmp_path / "artifacts/source_archive" / source.source_id
    archive_root.mkdir(parents=True)
    previous_relative = f"{source.source_id}/{_sha256(previous_body)}.html"
    current_relative = f"{source.source_id}/{_sha256(current_body)}.html"
    (tmp_path / "artifacts/source_archive" / previous_relative).write_bytes(previous_body)
    (tmp_path / "artifacts/source_archive" / current_relative).write_bytes(current_body)
    previous_semantic = semantic_content(previous_body, "text/html")
    current_semantic = semantic_content(current_body, "text/html")
    first_time = datetime(2026, 9, 2, 15, tzinfo=UTC)
    previous = SourceFetch.objects.create(
        fetch_id="fetch-review-previous",
        source=source,
        project=project,
        fetched_at=first_time,
        status=SourceFetch.Status.SUCCESS,
        requested_url=source.url,
        final_url=source.url,
        http_status=200,
        content_type="text/html",
        content_length=len(previous_body),
        content_sha256=_sha256(previous_body),
        semantic_sha256=_sha256(previous_semantic.encode("utf-8")),
        semantic_character_count=len(previous_semantic),
        archive_path=previous_relative,
        change_kind=SourceFetch.ChangeKind.BASELINE,
    )
    current = SourceFetch.objects.create(
        fetch_id="fetch-review-current",
        source=source,
        project=project,
        fetched_at=first_time + timedelta(hours=1),
        status=SourceFetch.Status.SUCCESS,
        requested_url=source.url,
        final_url=source.url,
        http_status=200,
        content_type="text/html",
        content_length=len(current_body),
        content_sha256=_sha256(current_body),
        semantic_sha256=_sha256(current_semantic.encode("utf-8")),
        semantic_character_count=len(current_semantic),
        archive_path=current_relative,
        previous_fetch=previous,
        previous_semantic_sha256=previous.semantic_sha256,
        exact_content_changed=True,
        change_kind=SourceFetch.ChangeKind.CHANGED,
    )
    return CandidateEvent.objects.create(
        candidate_id="candidate-review-workflow",
        project=project,
        source=source,
        detected_at=current.fetched_at,
        change_summary="Visible source content changed; analyst classification is required.",
        previous_fetch=previous,
        current_fetch=current,
        source_record={
            "url": source.url,
            "owner": source.owner,
            "source_type": source.source_type,
            "reliability": source.reliability,
        },
        evidence={
            "previous_fetch_id": previous.fetch_id,
            "previous_archive_path": previous.archive_path,
            "previous_content_sha256": previous.content_sha256,
            "previous_semantic_sha256": previous.semantic_sha256,
            "current_fetch_id": current.fetch_id,
            "current_archive_path": current.archive_path,
            "current_content_sha256": current.content_sha256,
            "current_semantic_sha256": current.semantic_sha256,
        },
    )


@pytest.mark.django_db
def test_acceptance_updates_project_and_snapshots_universe_atomically(review_candidate):
    reviewed_at = datetime(2026, 9, 2, 18, tzinfo=UTC)
    event = accept_candidate_review(
        candidate_id=review_candidate.candidate_id,
        reviewer="Analyst One",
        event_date=date(2026, 9, 2),
        event_type=ProjectEvent.EventType.CONSTRUCTION_START,
        direction=ProjectEvent.Direction.POSITIVE,
        severity=5,
        summary="Early construction started after financing closed.",
        why_it_matters="Physical execution materially improves the probability of commercial production.",
        confidence=Project.Confidence.HIGH,
        stage_after=Project.Stage.CONSTRUCTION,
        score_updates={"project_maturity": 4, "momentum": 5, "capital_strength": 4},
        reviewed_at=reviewed_at,
        snapshot_date=date(2026, 9, 2),
    )

    project = Project.objects.get(project_id=review_candidate.project_id)
    decision = CandidateDecision.objects.get(candidate=review_candidate)
    batch = SnapshotBatch.objects.get(trigger_event=event)
    snapshot = ProjectSnapshot.objects.get(batch=batch, project=project)
    assert decision.decision == CandidateDecision.Decision.ACCEPTED
    assert decision.evidence_verified is True
    assert project.current_stage == Project.Stage.CONSTRUCTION
    assert project.stage_confidence == Project.Confidence.HIGH
    assert project.project_maturity == 4
    assert project.overall_priority == 89
    assert batch.project_count == 1
    assert len(batch.manifest_sha256) == 64
    assert snapshot.origin == ProjectSnapshot.Origin.ANALYST_REVIEW
    assert snapshot.latest_event == event
    assert snapshot.scores["overall_priority"] == 89

    with pytest.raises(ReviewConflict, match="already has an analyst decision"):
        accept_candidate_review(
            candidate_id=review_candidate.candidate_id,
            reviewer="Analyst One",
            event_date=date(2026, 9, 2),
            event_type=ProjectEvent.EventType.CONSTRUCTION_START,
            direction=ProjectEvent.Direction.POSITIVE,
            severity=5,
            summary="Early construction started after financing closed.",
            why_it_matters="Physical execution improves production probability.",
            confidence=Project.Confidence.HIGH,
            reviewed_at=reviewed_at,
            snapshot_date=date(2026, 9, 2),
        )


@pytest.mark.django_db
def test_multiple_same_day_acceptances_create_distinct_immutable_batches(
    review_candidate, settings
):
    first_reviewed_at = datetime(2026, 9, 2, 18, tzinfo=UTC)
    first_event = accept_candidate_review(
        candidate_id=review_candidate.candidate_id,
        reviewer="Analyst One",
        event_date=date(2026, 9, 2),
        event_type=ProjectEvent.EventType.CONSTRUCTION_START,
        direction=ProjectEvent.Direction.POSITIVE,
        severity=5,
        summary="Early construction started after financing closed.",
        why_it_matters="Physical execution materially improves commercial production probability.",
        confidence=Project.Confidence.HIGH,
        stage_after=Project.Stage.CONSTRUCTION,
        score_updates={"project_maturity": 4, "momentum": 5},
        reviewed_at=first_reviewed_at,
        snapshot_date=date(2026, 9, 2),
    )

    source = review_candidate.source
    project = review_candidate.project
    previous = review_candidate.current_fetch
    next_body = b"<html><body><main>Commissioning began at the completed plant.</main></body></html>"
    next_relative = f"{source.source_id}/{_sha256(next_body)}.html"
    (settings.RADAR_ARCHIVE_ROOT / next_relative).write_bytes(next_body)
    next_semantic = semantic_content(next_body, "text/html")
    current = SourceFetch.objects.create(
        fetch_id="fetch-review-next",
        source=source,
        project=project,
        fetched_at=first_reviewed_at + timedelta(hours=1),
        status=SourceFetch.Status.SUCCESS,
        requested_url=source.url,
        final_url=source.url,
        http_status=200,
        content_type="text/html",
        content_length=len(next_body),
        content_sha256=_sha256(next_body),
        semantic_sha256=_sha256(next_semantic.encode("utf-8")),
        semantic_character_count=len(next_semantic),
        archive_path=next_relative,
        previous_fetch=previous,
        previous_semantic_sha256=previous.semantic_sha256,
        exact_content_changed=True,
        change_kind=SourceFetch.ChangeKind.CHANGED,
    )
    second_candidate = CandidateEvent.objects.create(
        candidate_id="candidate-review-same-day-second",
        project=project,
        source=source,
        detected_at=current.fetched_at,
        change_summary="A second material source transition requires review.",
        previous_fetch=previous,
        current_fetch=current,
        source_record=review_candidate.source_record,
        evidence={
            "previous_fetch_id": previous.fetch_id,
            "previous_archive_path": previous.archive_path,
            "previous_content_sha256": previous.content_sha256,
            "previous_semantic_sha256": previous.semantic_sha256,
            "current_fetch_id": current.fetch_id,
            "current_archive_path": current.archive_path,
            "current_content_sha256": current.content_sha256,
            "current_semantic_sha256": current.semantic_sha256,
        },
    )
    second_event = accept_candidate_review(
        candidate_id=second_candidate.candidate_id,
        reviewer="Analyst One",
        event_date=date(2026, 9, 2),
        event_type=ProjectEvent.EventType.PRODUCTION,
        direction=ProjectEvent.Direction.POSITIVE,
        severity=5,
        summary="Commissioning began at the completed processing plant.",
        why_it_matters="Commissioning materially shortens the remaining path to commercial output.",
        confidence=Project.Confidence.HIGH,
        stage_after=Project.Stage.PRODUCTION,
        score_updates={"project_maturity": 5},
        reviewed_at=first_reviewed_at + timedelta(hours=2),
        snapshot_date=date(2026, 9, 2),
    )

    assert SnapshotBatch.objects.filter(snapshot_date=date(2026, 9, 2)).count() == 2
    first_snapshot = ProjectSnapshot.objects.get(batch__trigger_event=first_event, project=project)
    second_snapshot = ProjectSnapshot.objects.get(batch__trigger_event=second_event, project=project)
    assert first_snapshot.snapshot_id != second_snapshot.snapshot_id
    assert first_snapshot.stage == Project.Stage.CONSTRUCTION
    assert second_snapshot.stage == Project.Stage.PRODUCTION
    assert first_snapshot.latest_event == first_event
    assert second_snapshot.latest_event == second_event


@pytest.mark.django_db
def test_rejection_preserves_candidate_without_creating_event_or_snapshot(review_candidate):
    decision = reject_candidate_review(
        candidate_id=review_candidate.candidate_id,
        reviewer="Analyst Two",
        reason="The wording changed but does not establish a sufficiently material project milestone.",
        reviewed_at=datetime(2026, 9, 2, 18, tzinfo=UTC),
    )

    assert decision.decision == CandidateDecision.Decision.REJECTED
    assert decision.event is None
    assert ProjectEvent.objects.count() == 0
    assert ProjectSnapshot.objects.count() == 0
    assert CandidateEvent.objects.filter(candidate_id=review_candidate.candidate_id).exists()


@pytest.mark.django_db
def test_corrupted_archive_blocks_review(review_candidate):
    comparison = compare_candidate_evidence(review_candidate)
    comparison.current.path.write_bytes(b"altered evidence")

    with pytest.raises(EvidenceIntegrityError, match="checksum failed"):
        reject_candidate_review(
            candidate_id=review_candidate.candidate_id,
            reviewer="Analyst Two",
            reason="This should not be persisted because evidence integrity failed.",
        )
    assert CandidateDecision.objects.count() == 0


@pytest.mark.django_db
def test_conflicting_candidate_evidence_metadata_blocks_review(review_candidate):
    review_candidate.evidence["current_content_sha256"] = "0" * 64
    review_candidate.save(update_fields=["evidence"])

    with pytest.raises(EvidenceIntegrityError, match="metadata conflicts"):
        reject_candidate_review(
            candidate_id=review_candidate.candidate_id,
            reviewer="Analyst Two",
            reason="This decision must not persist against inconsistent evidence metadata.",
        )
    assert CandidateDecision.objects.count() == 0


@pytest.mark.django_db
def test_review_pages_require_authentication_and_permission(client, review_candidate):
    queue_url = reverse("events:review_queue")
    response = client.get(queue_url)
    assert response.status_code == 302
    assert response.url.startswith("/admin/login/")

    user = get_user_model().objects.create_user(username="viewer", password="viewer-password")
    client.force_login(user)
    assert client.get(queue_url).status_code == 403


@pytest.mark.django_db
def test_authorized_analyst_can_review_and_download_exact_evidence(client, review_candidate):
    analyst = get_user_model().objects.create_superuser(
        username="analyst",
        email="analyst@example.test",
        password="analyst-password",
    )
    client.force_login(analyst)

    queue = client.get(reverse("events:review_queue"))
    detail = client.get(
        reverse("events:candidate_detail", kwargs={"candidate_id": review_candidate.candidate_id})
    )
    download = client.get(
        reverse(
            "events:download_evidence",
            kwargs={"candidate_id": review_candidate.candidate_id, "version": "current"},
        )
    )
    assert queue.status_code == 200
    assert b"Review Project" in queue.content
    assert detail.status_code == 200
    assert b"Early construction started" in detail.content
    assert download.status_code == 200
    assert b"".join(download.streaming_content) == (
        b"<html><body><main>Early construction started after financing closed.</main></body></html>"
    )
    assert download["Content-Disposition"].startswith("attachment;")
    assert download["X-Content-Type-Options"] == "nosniff"


@pytest.mark.django_db
def test_accept_form_records_review_outcome(client, review_candidate):
    analyst = get_user_model().objects.create_superuser(
        username="form-analyst",
        email="form@example.test",
        password="analyst-password",
    )
    client.force_login(analyst)
    accept_url = reverse(
        "events:accept_candidate", kwargs={"candidate_id": review_candidate.candidate_id}
    )
    response = client.post(
        accept_url,
        {
            "event_date": "2026-09-02",
            "event_type": ProjectEvent.EventType.CONSTRUCTION_START,
            "direction": ProjectEvent.Direction.POSITIVE,
            "severity": "5",
            "confidence": Project.Confidence.HIGH,
            "stage_after": Project.Stage.CONSTRUCTION,
            "summary": "Early construction started after financing closed.",
            "why_it_matters": "Physical execution materially improves commercial production probability.",
            "strategic_importance": "5",
            "project_maturity": "4",
            "momentum": "5",
            "capital_strength": "4",
            "bottleneck_impact": "4",
            "confirm_evidence": "on",
        },
    )
    assert response.status_code == 302
    assert CandidateDecision.objects.get(candidate=review_candidate).decision == "accepted"
    assert ProjectEvent.objects.count() == 1
    assert SnapshotBatch.objects.count() == 1
    detail = client.get(
        reverse("events:candidate_detail", kwargs={"candidate_id": review_candidate.candidate_id})
    )
    assert b"Recorded decision" in detail.content
    assert b"Accepted by" in detail.content
    assert b"form-analyst" in detail.content


@pytest.mark.django_db
def test_reject_form_records_auditable_decision(client, review_candidate):
    analyst = get_user_model().objects.create_superuser(
        username="rejecting-analyst",
        password="analyst-password",
    )
    client.force_login(analyst)
    response = client.post(
        reverse("events:reject_candidate", kwargs={"candidate_id": review_candidate.candidate_id}),
        {
            "reason": (
                "The wording changed, but it does not establish a material project milestone."
            )
        },
    )

    assert response.status_code == 302
    decision = CandidateDecision.objects.get(candidate=review_candidate)
    assert decision.decision == CandidateDecision.Decision.REJECTED
    assert decision.evidence_verified is True
    assert ProjectEvent.objects.count() == 0
    assert SnapshotBatch.objects.count() == 0
    detail = client.get(
        reverse("events:candidate_detail", kwargs={"candidate_id": review_candidate.candidate_id})
    )
    assert b"Recorded decision" in detail.content
    assert b"Rejected by" in detail.content
    assert b"rejecting-analyst" in detail.content


@pytest.mark.django_db
def test_invalid_accept_form_does_not_write_partial_state(client, review_candidate):
    analyst = get_user_model().objects.create_superuser(
        username="careful-analyst",
        password="analyst-password",
    )
    client.force_login(analyst)
    response = client.post(
        reverse("events:accept_candidate", kwargs={"candidate_id": review_candidate.candidate_id}),
        {
            "event_date": "2026-09-02",
            "event_type": ProjectEvent.EventType.CONSTRUCTION_START,
            "direction": ProjectEvent.Direction.POSITIVE,
            "severity": "5",
            "confidence": Project.Confidence.HIGH,
            "summary": "Too short",
            "why_it_matters": "This explanation is long enough to pass validation.",
        },
    )
    assert response.status_code == 400
    assert b"Ensure this value has at least 10 characters" in response.content
    assert CandidateDecision.objects.count() == 0
    assert ProjectEvent.objects.count() == 0
    assert SnapshotBatch.objects.count() == 0
