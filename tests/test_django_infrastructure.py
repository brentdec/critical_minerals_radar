import hashlib
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from apps.events.models import ProjectSnapshot
from apps.ingestion.models import ImportRun, Source, SourceFetch, SourceMonitor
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
