from __future__ import annotations

import csv
import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

from critical_minerals_radar.events import (
    EventStoreError,
    accept_candidate,
    create_event_snapshot,
    verify_event_snapshot,
)
from critical_minerals_radar.monitoring import FetchedDocument, SourceDefinition, record_observation
from critical_minerals_radar.normalization import create_snapshot, normalize_seed

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data" / "projects_seed.csv"


def _document(body: bytes, fetched_at: dt.datetime) -> FetchedDocument:
    return FetchedDocument(
        body=body,
        fetched_at=fetched_at,
        http_status=200,
        final_url="https://example.test/stibnite",
        content_type="text/html",
        etag="",
        last_modified="",
    )


class EventWorkflowTests(unittest.TestCase):
    def test_acceptance_rescore_and_event_snapshot_are_immutable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            seed = root / "data" / "projects_seed.csv"
            seed.parent.mkdir(parents=True)
            shutil.copyfile(SOURCE, seed)
            baseline_root = root / "snapshots"
            baseline_date = dt.date(2026, 8, 31)
            baseline_universe = normalize_seed(seed, as_of_date=baseline_date)
            create_snapshot(baseline_universe, baseline_root, baseline_date)
            baseline = baseline_root / baseline_date.isoformat()

            state = root / "data" / "monitoring"
            events = root / "data" / "events"
            archive = root / "artifacts" / "source_archive"
            registry = state / "source_registry.csv"
            registry.parent.mkdir(parents=True)
            registry.write_text(
                "source_id,project_id,source_type,owner,url,refresh_cadence,parser_strategy,reliability,active\n"
                "src-0123456789abcdef,stibnite,company_project_page,Example Operator,"
                "https://example.test/stibnite,weekly,html,4,true\n",
                encoding="utf-8",
            )
            source = SourceDefinition(
                source_id="src-0123456789abcdef",
                project_id="stibnite",
                source_type="company_project_page",
                owner="Example Operator",
                url="https://example.test/stibnite",
                refresh_cadence="weekly",
                parser_strategy="html",
                reliability=4,
                active=True,
            )
            first_time = dt.datetime(2026, 8, 31, 10, tzinfo=dt.UTC)
            record_observation(
                source,
                _document(b"<html><body>Construction pending</body></html>", first_time),
                state_root=state,
                archive_root=archive,
            )
            changed = record_observation(
                source,
                _document(
                    b"<html><body>Early construction started</body></html>",
                    first_time + dt.timedelta(hours=1),
                ),
                state_root=state,
                archive_root=archive,
            )
            candidate_id = changed.candidate_id or ""
            event = accept_candidate(
                state_root=state,
                events_root=events,
                archive_root=archive,
                canonical_projects_path=ROOT / "data" / "normalized" / "projects.csv",
                candidate_id=candidate_id,
                reviewer="analyst@example.test",
                event_date=baseline_date,
                event_type="construction_start",
                direction="positive",
                severity=5,
                summary="Early construction started.",
                why_it_matters="The project moved from financing into physical execution.",
                confidence="high",
                stage_after="construction",
                score_updates={"project_maturity": 5},
                reviewed_at=first_time + dt.timedelta(hours=2),
            )

            self.assertEqual(event["stage_before"], "financing")
            self.assertEqual(event["stage_after"], "construction")
            self.assertTrue((state / "decisions" / f"{candidate_id}.json").is_file())
            self.assertTrue((events / f"{event['event_id']}.json").is_file())

            repeated = accept_candidate(
                state_root=state,
                events_root=events,
                archive_root=archive,
                canonical_projects_path=ROOT / "data" / "normalized" / "projects.csv",
                candidate_id=candidate_id,
                reviewer="analyst@example.test",
                event_date=baseline_date,
                event_type="construction_start",
                direction="positive",
                severity=5,
                summary="Early construction started.",
                why_it_matters="The project moved from financing into physical execution.",
                confidence="high",
                stage_after="construction",
                score_updates={"project_maturity": 5},
                reviewed_at=first_time + dt.timedelta(hours=3),
            )
            self.assertEqual(repeated["event_id"], event["event_id"])

            with self.assertRaises(EventStoreError):
                accept_candidate(
                    state_root=state,
                    events_root=events,
                    archive_root=archive,
                    canonical_projects_path=ROOT / "data" / "normalized" / "projects.csv",
                    candidate_id=candidate_id,
                    reviewer="analyst@example.test",
                    event_date=baseline_date,
                    event_type="construction_start",
                    direction="positive",
                    severity=5,
                    summary="Conflicting summary.",
                    why_it_matters="The project moved into execution.",
                    confidence="high",
                    stage_after="construction",
                    score_updates={"project_maturity": 5},
                    reviewed_at=first_time + dt.timedelta(hours=3),
                )

            next_date = dt.date(2026, 9, 1)
            self.assertTrue(
                create_event_snapshot(
                    seed_path=seed,
                    baseline_snapshot_dir=baseline,
                    registry_path=registry,
                    events_root=events,
                    archive_root=archive,
                    snapshot_root=baseline_root,
                    snapshot_date=next_date,
                )
            )
            event_snapshot = baseline_root / next_date.isoformat()
            result = verify_event_snapshot(
                event_snapshot,
                baseline_snapshot_dir=baseline,
                archive_root=archive,
            )
            self.assertEqual(result, {
                "status": "verified",
                "snapshot_date": "2026-09-01",
                "projects": 30,
                "events": 1,
            })
            self.assertFalse(
                create_event_snapshot(
                    seed_path=seed,
                    baseline_snapshot_dir=baseline,
                    registry_path=registry,
                    events_root=events,
                    archive_root=archive,
                    snapshot_root=baseline_root,
                    snapshot_date=next_date,
                )
            )

            with (event_snapshot / "normalized" / "projects.csv").open(newline="", encoding="utf-8") as handle:
                projects = {row["project_id"]: row for row in csv.DictReader(handle)}
            self.assertEqual(projects["stibnite"]["current_stage"], "construction")
            self.assertEqual(projects["stibnite"]["overall_priority"], "100")
            with (event_snapshot / "project_events.csv").open(newline="", encoding="utf-8") as handle:
                project_events = list(csv.DictReader(handle))
            self.assertEqual(project_events[0]["current_content_sha256"], event["evidence"]["current_content_sha256"])


if __name__ == "__main__":
    unittest.main()
