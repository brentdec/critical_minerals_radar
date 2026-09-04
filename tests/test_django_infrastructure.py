import hashlib
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from apps.events.models import CandidateDecision, ProjectEvent, ProjectSnapshot
from apps.ingestion.models import CandidateEvent, ImportRun, Source, SourceFetch, SourceMonitor
from apps.ingestion.services.bootstrap import BootstrapDataError, bootstrap_repository
from apps.projects.models import Project, ProjectMaterial, ProjectSignal, ProjectWatchTrigger


@pytest.mark.django_db
def test_bootstrap_imports_preserved_baseline_and_is_idempotent():
    first_counts = bootstrap_repository()
    second_counts = bootstrap_repository()

    expected = {
        "project_materials": 57,
        "project_signals": 30,
        "project_snapshots": 30,
        "project_source_links": 60,
        "project_watch_triggers": 133,
        "projects": 30,
        "source_fetches": 13,
        "source_monitors": 5,
        "sources": 60,
    }
    assert first_counts == expected
    assert second_counts == expected
    assert Project.objects.count() == 30
    assert ProjectMaterial.objects.count() == 57
    assert ProjectSignal.objects.count() == 30
    assert ProjectWatchTrigger.objects.count() == 133
    assert Source.objects.count() == 60
    assert SourceMonitor.objects.count() == 5
    assert SourceFetch.objects.count() == 13
    assert ProjectSnapshot.objects.count() == 30
    assert ImportRun.objects.filter(status=ImportRun.Status.SUCCEEDED).count() == 2


@pytest.mark.django_db
def test_snapshot_manifest_and_fetch_history_remain_bound_to_preserved_evidence():
    bootstrap_repository()
    root = Path(settings.BASE_DIR)
    manifest = root / "snapshots/2026-08-31/manifest.json"
    expected_manifest_hash = hashlib.sha256(manifest.read_bytes()).hexdigest()

    assert set(ProjectSnapshot.objects.values_list("source_manifest_sha256", flat=True)) == {
        expected_manifest_hash
    }
    for fetch in SourceFetch.objects.exclude(previous_fetch=None):
        assert fetch.previous_fetch.source_id == fetch.source_id
        assert fetch.previous_fetch.fetched_at <= fetch.fetched_at
        archive = root / "artifacts/source_archive" / fetch.archive_path
        assert archive.is_file()
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == fetch.content_sha256


@pytest.mark.django_db
def test_dry_run_rolls_back_domain_rows_and_does_not_create_import_run():
    counts = bootstrap_repository(dry_run=True)

    assert counts["projects"] == 30
    assert Project.objects.count() == 0
    assert SourceFetch.objects.count() == 0
    assert ImportRun.objects.count() == 0


@pytest.mark.django_db
def test_bootstrap_rejects_conflicting_immutable_evidence():
    bootstrap_repository()
    fetch = SourceFetch.objects.order_by("fetch_id").first()
    fetch.content_sha256 = "0" * 64
    fetch.save(update_fields=["content_sha256"])

    with pytest.raises(BootstrapDataError, match="conflicting fields"):
        bootstrap_repository()

    assert ImportRun.objects.filter(status=ImportRun.Status.FAILED).count() == 1


@pytest.mark.django_db
def test_bootstrap_replays_events_instead_of_resetting_analyst_project_state():
    bootstrap_repository()
    project = Project.objects.order_by("project_id").first()
    source = Source.objects.order_by("source_id").first()
    reviewed_at = datetime(2026, 9, 2, 18, tzinfo=UTC)
    previous = SourceFetch.objects.create(
        fetch_id="fetch-replay-previous",
        source=source,
        project=project,
        fetched_at=reviewed_at,
        status=SourceFetch.Status.SUCCESS,
        requested_url=source.url,
        final_url=source.url,
        http_status=200,
        content_type="text/plain",
        content_length=8,
        content_sha256="1" * 64,
        semantic_sha256="2" * 64,
        semantic_character_count=8,
        archive_path="replay/previous.txt",
        change_kind=SourceFetch.ChangeKind.BASELINE,
    )
    current = SourceFetch.objects.create(
        fetch_id="fetch-replay-current",
        source=source,
        project=project,
        fetched_at=reviewed_at,
        status=SourceFetch.Status.SUCCESS,
        requested_url=source.url,
        final_url=source.url,
        http_status=200,
        content_type="text/plain",
        content_length=8,
        content_sha256="3" * 64,
        semantic_sha256="4" * 64,
        semantic_character_count=8,
        archive_path="replay/current.txt",
        previous_fetch=previous,
        previous_semantic_sha256=previous.semantic_sha256,
        exact_content_changed=True,
        change_kind=SourceFetch.ChangeKind.CHANGED,
    )
    candidate = CandidateEvent.objects.create(
        candidate_id="candidate-bootstrap-replay",
        project=project,
        source=source,
        detected_at=reviewed_at,
        change_summary="Material construction milestone",
        previous_fetch=previous,
        current_fetch=current,
    )
    event = ProjectEvent.objects.create(
        event_id="event-bootstrap-replay",
        candidate=candidate,
        project=project,
        source=source,
        event_date=date(2026, 9, 2),
        detected_at=reviewed_at,
        reviewed_at=reviewed_at,
        reviewer="Replay Analyst",
        event_type=ProjectEvent.EventType.CONSTRUCTION_START,
        direction=ProjectEvent.Direction.POSITIVE,
        severity=5,
        stage_before=project.current_stage,
        stage_after=Project.Stage.CONSTRUCTION,
        summary="Construction started.",
        why_it_matters="The project has moved into physical execution.",
        source_url=source.url,
        source_tier=ProjectEvent.SourceTier.COMPANY,
        confidence=Project.Confidence.HIGH,
        score_updates={"project_maturity": 5, "momentum": 5},
    )
    CandidateDecision.objects.create(
        decision_id="decision-bootstrap-replay",
        candidate=candidate,
        decision=CandidateDecision.Decision.ACCEPTED,
        event=event,
        reviewed_at=reviewed_at,
        reviewer="Replay Analyst",
        reason="Accepted as a material event.",
        evidence_verified=True,
        raw_record={"snapshot_date": "2026-09-03"},
    )

    bootstrap_repository()

    project.refresh_from_db()
    assert project.current_stage == Project.Stage.CONSTRUCTION
    assert project.stage_confidence == Project.Confidence.HIGH
    assert project.project_maturity == 5
    assert project.momentum == 5
    assert project.last_checked_at == date(2026, 9, 3)


@pytest.mark.django_db
def test_health_and_readiness_endpoints(client):
    health = client.get(reverse("healthz"))
    ready = client.get(reverse("readyz"))

    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"


@pytest.mark.django_db
def test_root_landing_page_replaces_default_404(client):
    response = client.get(reverse("home"))

    assert response.status_code == 200
    assert b"Critical Minerals Radar" in response.content
    assert b"Tracked projects" in response.content
