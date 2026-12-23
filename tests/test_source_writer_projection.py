"""Actual disposable Django projection regression; no native source calls."""
from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from apps.events.models import ProjectEvent
from apps.ingestion.models import CandidateEvent, ImportRun, SourceFetch
from apps.ingestion.services import bootstrap as bootstrap_service
from critical_minerals_radar import monitoring as m


@pytest.mark.django_db
def test_bootstrap_holds_missing_candidate_and_changing_projection(tmp_path, settings, monkeypatch):
    root = tmp_path / "isolated-root"
    repo = Path(settings.BASE_DIR)
    for relative in ("data", "artifacts/source_archive", "snapshots/2026-08-31"):
        shutil.copytree(repo / relative, root / relative)
    state, archive = root / "data/monitoring", root / "artifacts/source_archive"
    definitions = m.load_registry(
        state / "source_registry.csv", canonical_sources_path=root / "data/normalized/sources.csv",
        canonical_projects_path=root / "data/normalized/projects.csv",
    )
    source = next(item for item in definitions if item.source_id == "src-b3222625f0946b71")
    now = dt.datetime(2026, 12, 20, 12, tzinfo=dt.UTC)

    def forbidden(*args, **kwargs):
        pytest.fail("Native source acquisition forbidden")

    monkeypatch.setattr(m, "urlopen", forbidden)
    monkeypatch.setattr(m, "build_opener", forbidden)

    def observe(text, offset):
        document = m.FetchedDocument(
            f"<html><body>{text}</body></html>".encode(), now + dt.timedelta(seconds=offset),
            200, source.url, "text/html", "", "",
        )
        return m.record_observation(source, document, state_root=state, archive_root=archive)

    writer = m._write_immutable_json

    def interrupt(path, payload):
        if path.parent.name == "candidates":
            raise RuntimeError("Synthetic candidate publication interruption")
        return writer(path, payload)

    with patch.object(m, "_write_immutable_json", interrupt), pytest.raises(RuntimeError):
        observe("Synthetic change held", 0)
    with pytest.raises(bootstrap_service.BootstrapDataError, match="Receipt/candidate projection held"):
        bootstrap_service.bootstrap_repository(root=root)
    assert SourceFetch.objects.count() == CandidateEvent.objects.count() == ProjectEvent.objects.count() == 0
    assert ImportRun.objects.filter(status=ImportRun.Status.FAILED).count() == 1
    assert observe("Synthetic change held", 1).reconciled_candidates == 1
    original = bootstrap_service._import_snapshots

    def changing_projection(root_path, counts):
        observe("Synthetic additional candidate", 2)
        return original(root_path, counts)

    with patch.object(bootstrap_service, "_import_snapshots", changing_projection):
        with pytest.raises(bootstrap_service.BootstrapDataError, match="projection changed during import"):
            bootstrap_service.bootstrap_repository(root=root)
    assert SourceFetch.objects.count() == CandidateEvent.objects.count() == ProjectEvent.objects.count() == 0
    assert ImportRun.objects.filter(status=ImportRun.Status.FAILED).count() == 2
    accepted = bootstrap_service.bootstrap_repository(root=root)
    assert accepted == bootstrap_service.bootstrap_repository(root=root)
    assert accepted["source_fetches"] == 16 and accepted["candidate_events"] == 2
    assert SourceFetch.objects.count() == 16 and CandidateEvent.objects.count() == 2
    assert ProjectEvent.objects.count() == 0
