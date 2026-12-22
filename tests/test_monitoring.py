from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from critical_minerals_radar.monitoring import (
    FetchedDocument,
    SourceDefinition,
    audit_monitoring_state,
    load_candidate,
    load_registry,
    monitor_registry,
    record_observation,
    semantic_content,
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


    def test_retained_matawinie_monitor_persists_isolated_evidence_and_audits_corruption(self) -> None:
        definitions = load_registry(
            REGISTRY,
            canonical_sources_path=CANONICAL_SOURCES,
            canonical_projects_path=CANONICAL_PROJECTS,
        )
        source = next(item for item in definitions if item.source_id == "src-126c7397766953e1")
        prior_ids = (
            "fetch-65e7484a5bb949a0a6968d3d",
            "fetch-87a7396024a6a44f7f15832a",
            "fetch-1f52a20a2064e8f6ca1a9738",
        )
        prior_dir = ROOT / "data" / "monitoring" / "fetches" / source.source_id
        retained_archive = ROOT / "artifacts" / "source_archive"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            archive = root / "archive"
            fetch_dir = state / "fetches" / source.source_id
            fetch_dir.mkdir(parents=True)
            for fetch_id in prior_ids:
                receipt = prior_dir / f"{fetch_id}.json"
                shutil.copyfile(receipt, fetch_dir / receipt.name)
                record = json.loads(receipt.read_text(encoding="utf-8"))
                relative = Path(record["archive_path"])
                self.assertEqual(relative.parent.as_posix(), source.source_id)
                destination = archive / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(retained_archive / relative, destination)

            audit = audit_monitoring_state([source], state_root=state, archive_root=archive)
            self.assertEqual(audit["status"], "ready")
            prior = json.loads((fetch_dir / f"{prior_ids[-1]}.json").read_text(encoding="utf-8"))
            prior_body = (archive / prior["archive_path"]).read_bytes()
            self.assertEqual(
                hashlib.sha256(prior_body).hexdigest(),
                "97f9b446b670a914fb65dcfd122322073a1036040fcacbe0a188f00f51aea422",
            )
            # An appended HTML comment models representation-only drift, not a new source event.
            body = prior_body + b"<!-- isolated persistence fixture only -->"
            exact = hashlib.sha256(body).hexdigest()
            semantic = hashlib.sha256(semantic_content(body, prior["content_type"]).encode("utf-8")).hexdigest()
            self.assertEqual(semantic, prior["semantic_sha256"])
            observed_at = dt.datetime(2026, 9, 1, 0, tzinfo=dt.UTC)

            def retained_fetcher(selected, *, fetched_at, timeout):
                self.assertEqual(selected, source)
                self.assertEqual(fetched_at, observed_at)
                self.assertEqual(timeout, 1.0)
                return FetchedDocument(
                    body=body, fetched_at=fetched_at, http_status=200,
                    final_url=source.url, content_type=prior["content_type"],
                    etag="", last_modified=prior["last_modified"],
                )

            def run_fixture():
                return monitor_registry(
                    [source], state_root=state, archive_root=archive,
                    source_ids={source.source_id}, fetched_at=observed_at,
                    timeout=1.0, fetcher=retained_fetcher,
                )

            first = run_fixture()
            row = first["observations"][0]
            self.assertEqual((first["successful"], first["errors"], first["unchanged"]), (1, 0, 1))
            self.assertTrue(row["fetch_created"])
            self.assertIsNone(row["candidate_id"])
            receipt_path = fetch_dir / f"{row['fetch_id']}.json"
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(receipt["previous_fetch_id"], prior_ids[-1])
            self.assertEqual(receipt["content_sha256"], exact)
            self.assertEqual(receipt["semantic_sha256"], semantic)
            self.assertTrue(receipt["exact_content_changed"])
            self.assertEqual(receipt["requested_url"], source.url)
            archived = archive / receipt["archive_path"]
            self.assertEqual(archived.read_bytes(), body)
            self.assertFalse(run_fixture()["observations"][0]["fetch_created"])
            self.assertEqual(len(list(fetch_dir.glob("fetch-*.json"))), 4)
            self.assertEqual(len(list(archive.glob("*/*"))), 4)
            self.assertEqual(list((state / "candidates").glob("candidate-*.json")), [])
            audit = audit_monitoring_state([source], state_root=state, archive_root=archive)
            self.assertEqual(audit["status"], "ready")

            archived.write_bytes(b"<html>wrong isolated archive bytes</html>")
            bad = audit_monitoring_state([source], state_root=state, archive_root=archive)
            self.assertEqual(bad["status"], "not_ready")
            self.assertIn(f"archive_checksum:{row['fetch_id']}", bad["audit_errors"])
            self.assertIn(f"semantic_checksum:{row['fetch_id']}", bad["audit_errors"])
            archived.unlink()
            missing = audit_monitoring_state([source], state_root=state, archive_root=archive)
            self.assertEqual(missing["status"], "not_ready")
            self.assertIn(f"missing_archive:{row['fetch_id']}", missing["audit_errors"])


if __name__ == "__main__":
    unittest.main()
