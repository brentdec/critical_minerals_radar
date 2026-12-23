"""Django-local DOJ evidence reader; no source requests or registry activation."""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from apps.events.models import CandidateDecision, ProjectEvent, ProjectSnapshot, SnapshotBatch
from apps.events.services.review import (
    EvidenceIntegrityError,
    accept_candidate_review,
    compare_candidate_evidence,
    reject_candidate_review,
)
from apps.ingestion.models import CandidateEvent, Source, SourceFetch, SourceMonitor
from apps.ingestion.services.bootstrap import (
    BootstrapDataError,
    _import_decisions,
    _import_events,
    _reconcile_project_state,
)
from apps.projects.models import Project
from critical_minerals_radar import monitoring as m
from tests import test_stibnite_doj_metadata as fixture_source


@pytest.fixture
def doj_candidate(db, settings, tmp_path):
    settings.RADAR_ARCHIVE_ROOT = tmp_path / "archive"
    fixture = fixture_source.StibniteDOJTests()
    fixture.setUp()
    definition = fixture.source
    project = Project.objects.create(
        project_id="stibnite", project_name="Stibnite", operator="Fixture",
        asset_type=Project.AssetType.INTEGRATED, country=Project.Country.US, region="Idaho",
        current_stage=Project.Stage.FINANCING, stage_confidence=Project.Confidence.MEDIUM,
        strategic_importance=5, project_maturity=3, momentum=3, capital_strength=2,
        bottleneck_impact=4, overall_priority=69, last_checked_at=date(2026, 8, 31),
    )
    source = Source.objects.create(
        source_id=definition.source_id, url=definition.url, source_type=definition.source_type,
        owner=definition.owner, reliability=definition.reliability,
    )
    SourceMonitor.objects.create(
        source=source, project=project, active=True, refresh_cadence="weekly", parser_strategy="doj_metadata",
    )
    state = tmp_path / "state"
    previous_doc = m.FetchedDocument(
        fixture.body(), fixture.now, 200, definition.url, "application/json", "", "", 0,
    )
    empty = {"metadata": {
        "responseInfo": {"status": 200}, "resultset": {"count": "0", "pagesize": "20", "page": 0},
    }, "results": []}
    current_doc = replace(previous_doc, body=fixture.body(empty), fetched_at=fixture.now + timedelta(days=7))
    outcomes = [m.record_observation(definition, doc, state_root=state, archive_root=settings.RADAR_ARCHIVE_ROOT)
                for doc in (previous_doc, current_doc)]
    records = [
        json.loads((state / "fetches" / source.source_id / f"{outcome.fetch_id}.json").read_text())
        for outcome in outcomes
    ]
    fetches = []
    fields = (
        "fetch_id", "status", "requested_url", "final_url", "http_status", "content_type",
        "content_length", "content_sha256", "semantic_sha256", "semantic_character_count",
        "archive_path", "previous_semantic_sha256", "exact_content_changed", "change_kind",
    )
    for raw, doc in zip(records, (previous_doc, current_doc), strict=True):
        fetches.append(SourceFetch.objects.create(
            source=source, project=project, fetched_at=doc.fetched_at,
            previous_fetch=fetches[-1] if fetches else None, raw_record=raw,
            **{key: raw[key] for key in fields},
        ))
    record = m.load_candidate(state, outcomes[-1].candidate_id)
    candidate = CandidateEvent.objects.create(
        candidate_id=record["candidate_id"], source=source, project=project, detected_at=current_doc.fetched_at,
        change_summary=record["change_summary"], previous_fetch=fetches[0], current_fetch=fetches[1],
        source_record=record["source"], evidence=record["evidence"],
    )
    return CandidateEvent.objects.get(pk=candidate.pk)


def test_doj_semantic_comparison_and_authorized_exact_download(client, doj_candidate, settings, monkeypatch):
    comparison = compare_candidate_evidence(doj_candidate)
    assert comparison.previous.semantic_text != comparison.current.semantic_text
    assert json.loads(comparison.current.semantic_text)["results"] == []
    expected = comparison.current.body
    url = reverse("events:download_evidence", args=(doj_candidate.pk, "current"))
    assert client.get(url).status_code == 302
    viewer = get_user_model().objects.create_user(username="viewer")
    client.force_login(viewer)
    assert client.get(url).status_code == 403
    analyst = get_user_model().objects.create_superuser(username="analyst")
    client.force_login(analyst)
    archive = Path(settings.RADAR_ARCHIVE_ROOT) / doj_candidate.current_fetch.archive_path
    original = m._read_doj_archive
    def read_once(*args, **kwargs):
        body = original(*args, **kwargs)
        archive.unlink()
        return body
    monkeypatch.setattr(m, "_read_doj_archive", read_once)
    response = client.get(url)
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == expected
    assert response["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("field,value", [
    ("redirect_count", False), ("http_status", 200.0), ("fetched_at", "2026-12-30T02:18:55+00:00"),
    ("content_length", 0), ("semantic_sha256", "0" * 64), ("archive_path", "../other.json"),
    ("fetch_id", "fetch-wrong"),
])
def test_doj_raw_receipt_corruption_held(doj_candidate, field, value):
    fetch = doj_candidate.current_fetch
    fetch.raw_record = {**fetch.raw_record, field: value}
    fetch.save(update_fields=["raw_record"])
    with pytest.raises(EvidenceIntegrityError):
        compare_candidate_evidence(doj_candidate)


def test_doj_typed_projection_and_source_monitor_held(doj_candidate):
    fetch = doj_candidate.current_fetch
    fetch.content_length += 1
    with pytest.raises(EvidenceIntegrityError):
        compare_candidate_evidence(doj_candidate)
    fetch.content_length -= 1
    monitor = fetch.source.monitor
    monitor.active = False
    with pytest.raises(EvidenceIntegrityError):
        compare_candidate_evidence(doj_candidate)


def test_doj_archive_symlink_and_digest_held(doj_candidate, settings, tmp_path):
    fetch = doj_candidate.current_fetch
    path = Path(settings.RADAR_ARCHIVE_ROOT) / fetch.archive_path
    content = path.read_bytes()
    path.write_bytes(b"x" * len(content))
    with pytest.raises(EvidenceIntegrityError):
        compare_candidate_evidence(doj_candidate)
    path.unlink()
    target = tmp_path / "outside.json"
    target.write_bytes(content)
    path.symlink_to(target)
    with pytest.raises(EvidenceIntegrityError):
        compare_candidate_evidence(doj_candidate)


def test_doj_title_index_cannot_create_project_event(doj_candidate):
    project = doj_candidate.project
    stage = project.current_stage
    score = project.project_maturity
    baseline = (
        ProjectEvent.objects.count(), CandidateDecision.objects.count(),
        ProjectSnapshot.objects.count(), SnapshotBatch.objects.count(),
    )
    reviewed = doj_candidate.detected_at + timedelta(days=1)
    with pytest.raises(EvidenceIntegrityError, match="original-release verification"):
        accept_candidate_review(
            candidate_id=doj_candidate.pk, reviewer="analyst", event_date=timezone.localdate(reviewed),
            event_type="construction_start", direction="positive", severity=5,
            summary="Unverified physical construction", why_it_matters="Unverified interpretation",
            confidence="high", stage_after="construction", score_updates={"project_maturity": 5},
            reviewed_at=reviewed,
        )
    assert baseline == (
        ProjectEvent.objects.count(), CandidateDecision.objects.count(),
        ProjectSnapshot.objects.count(), SnapshotBatch.objects.count(),
    )
    project.refresh_from_db()
    assert project.current_stage == stage
    assert project.project_maturity == score
    assert compare_candidate_evidence(doj_candidate).current.semantic_text


@pytest.mark.parametrize("field", ["previous_fetch_id", "current_content_sha256", "current_semantic_sha256"])
def test_doj_download_holds_mismatched_candidate_metadata(client, doj_candidate, field):
    analyst = get_user_model().objects.create_superuser(username="analyst")
    client.force_login(analyst)
    doj_candidate.evidence = {**doj_candidate.evidence, field: "mismatch"}
    doj_candidate.save(update_fields=["evidence"])
    url = reverse("events:download_evidence", args=(doj_candidate.pk, "current"))
    response = client.get(url)
    assert response.status_code == 409
    assert not response.streaming


def test_doj_verified_metadata_can_be_rejected_without_event(doj_candidate):
    decision = reject_candidate_review(
        candidate_id=doj_candidate.pk, reviewer="analyst", reason="No material event verified",
        reviewed_at=doj_candidate.detected_at + timedelta(days=1),
    )
    assert decision.decision == CandidateDecision.Decision.REJECTED
    assert not ProjectEvent.objects.exists()
    assert not SnapshotBatch.objects.exists()


def test_doj_bootstrap_event_and_accepted_decision_hold(doj_candidate, tmp_path):
    root = tmp_path / "import"
    events = root / "data" / "events"
    events.mkdir(parents=True)
    event_path = events / "event-invented.json"
    record = {
        "event_id": "event-invented", "candidate_id": doj_candidate.pk,
        "source_id": doj_candidate.source_id, "source_url": doj_candidate.source.url,
        "evidence": doj_candidate.evidence,
    }
    legacy = Source.objects.create(
        source_id="src-0000000000000000", url="https://example.test/legacy", source_type="agency_page",
        owner="Fixture", reliability=5,
    )
    masked = {**record, "source_id": legacy.pk, "source_url": legacy.url, "evidence": {}}
    before = ProjectEvent.objects.count()
    for event in (record, masked):
        event_path.write_text(json.dumps(event))
        counts = Counter()
        with pytest.raises(BootstrapDataError, match="original-release verification"):
            _import_events(root, counts)
        assert counts["project_events"] == 0
        assert ProjectEvent.objects.count() == before
    decisions = root / "data" / "monitoring" / "decisions"
    decisions.mkdir(parents=True)
    (decisions / f"{doj_candidate.pk}.json").write_text(json.dumps({
        "candidate_id": doj_candidate.pk, "decision": "accepted",
    }))
    with pytest.raises(BootstrapDataError, match="original-release verification"):
        _import_decisions(root, Counter())
    assert not CandidateDecision.objects.exists()


def test_doj_existing_event_cannot_replay_project_scores(doj_candidate, tmp_path):
    project = doj_candidate.project
    before = project.project_maturity
    reviewed = doj_candidate.detected_at + timedelta(days=1)
    ProjectEvent.objects.create(
        event_id="event-invented", candidate=doj_candidate, project=project, source=doj_candidate.source,
        event_date=timezone.localdate(reviewed), detected_at=doj_candidate.detected_at,
        reviewed_at=reviewed, reviewer="fixture", event_type="construction_start", direction="positive",
        severity=5, stage_before=project.current_stage, stage_after="construction",
        summary="Unverified construction", why_it_matters="Fixture", source_url=doj_candidate.source.url,
        source_tier="government", confidence="high", score_updates={"project_maturity": 5},
        evidence=doj_candidate.evidence,
    )
    baseline = tmp_path / "data" / "normalized"
    baseline.mkdir(parents=True)
    (baseline / "projects.csv").write_text(
        "project_id,current_stage,stage_confidence,strategic_importance,project_maturity,momentum,"
        "capital_strength,bottleneck_impact,last_checked_at\n"
        f"{project.pk},{project.current_stage},{project.stage_confidence},{project.strategic_importance},"
        f"{project.project_maturity},{project.momentum},{project.capital_strength},"
        f"{project.bottleneck_impact},{project.last_checked_at.isoformat()}\n"
    )
    with pytest.raises(BootstrapDataError, match="original-release verification"):
        _reconcile_project_state(tmp_path)
    project.refresh_from_db()
    assert project.project_maturity == before
    assert project.current_stage != "construction"
