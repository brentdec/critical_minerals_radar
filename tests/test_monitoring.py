from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from critical_minerals_radar.monitoring import (
    FetchedDocument,
    SourceDefinition,
    audit_monitoring_state,
    load_candidate,
    load_registry,
    record_observation,
    verify_evidence,
)

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "data" / "monitoring" / "source_registry.csv"
CANONICAL_SOURCES = ROOT / "data" / "normalized" / "sources.csv"
CANONICAL_PROJECTS = ROOT / "data" / "normalized" / "projects.csv"


def _document(body: bytes, fetched_at: dt.datetime) -> FetchedDocument:
    return FetchedDocument(
        body=body,
        fetched_at=fetched_at,
        http_status=200,
        final_url="https://example.test/project",
        content_type="text/html; charset=utf-8",
        etag="",
        last_modified="",
    )


class SourceMonitoringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = SourceDefinition(
            source_id="src-0123456789abcdef",
            project_id="stibnite",
            source_type="company_project_page",
            owner="Example Operator",
            url="https://example.test/project",
            refresh_cadence="weekly",
            parser_strategy="html",
            reliability=4,
            active=True,
        )

    def test_committed_registry_matches_canonical_sources_and_projects(self) -> None:
        definitions = load_registry(
            REGISTRY,
            canonical_sources_path=CANONICAL_SOURCES,
            canonical_projects_path=CANONICAL_PROJECTS,
        )

        self.assertEqual(len(definitions), 5)
        self.assertTrue(all(source.active for source in definitions))
        self.assertEqual({source.project_id for source in definitions}, {
            "graphite-creek",
            "hermosa",
            "matawinie",
            "stibnite",
            "thacker-pass",
        })
        audit = audit_monitoring_state(
            definitions,
            state_root=ROOT / "data" / "monitoring",
            archive_root=ROOT / "artifacts" / "source_archive",
        )
        self.assertEqual(audit["status"], "ready")
        self.assertEqual(audit["source_coverage_rate"], 1.0)

    def test_semantic_change_creates_one_candidate_and_replay_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            archive = root / "archive"
            first_time = dt.datetime(2026, 8, 31, 10, tzinfo=dt.UTC)
            script_only_time = first_time + dt.timedelta(minutes=1)
            change_time = first_time + dt.timedelta(minutes=2)
            replay_time = first_time + dt.timedelta(minutes=3)

            baseline = record_observation(
                self.source,
                _document(b"<html><body>Construction pending</body><script>nonce=1</script></html>", first_time),
                state_root=state,
                archive_root=archive,
            )
            script_only = record_observation(
                self.source,
                _document(
                    b"<html><body>Construction pending</body><script>nonce=2</script></html>",
                    script_only_time,
                ),
                state_root=state,
                archive_root=archive,
            )
            changed = record_observation(
                self.source,
                _document(b"<html><body>Early construction started</body></html>", change_time),
                state_root=state,
                archive_root=archive,
            )
            replay = record_observation(
                self.source,
                _document(b"<html><body>Early construction started</body></html>", replay_time),
                state_root=state,
                archive_root=archive,
            )

            self.assertEqual(baseline.change_kind, "baseline")
            self.assertEqual(script_only.change_kind, "unchanged")
            self.assertEqual(changed.change_kind, "changed")
            self.assertTrue(changed.candidate_created)
            self.assertEqual(replay.change_kind, "unchanged")
            self.assertIsNone(replay.candidate_id)
            self.assertEqual(len(list((state / "candidates").glob("*.json"))), 1)
            self.assertEqual(len(list((state / "fetches" / self.source.source_id).glob("*.json"))), 4)

            candidate = load_candidate(state, changed.candidate_id or "")
            verify_evidence(candidate, archive)
            current_path = archive / candidate["evidence"]["current_archive_path"]
            self.assertEqual(current_path.read_bytes(), b"<html><body>Early construction started</body></html>")

            script_fetch = json.loads(
                (state / "fetches" / self.source.source_id / f"{script_only.fetch_id}.json").read_text()
            )
            self.assertTrue(script_fetch["exact_content_changed"])
            self.assertEqual(script_fetch["change_kind"], "unchanged")


if __name__ == "__main__":
    unittest.main()
