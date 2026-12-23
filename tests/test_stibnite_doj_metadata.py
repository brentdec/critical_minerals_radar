"""Offline source-bound fixtures for DOJ Stibnite supplemental metadata."""
import copy
import datetime as dt
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

from critical_minerals_radar import monitoring as m
from critical_minerals_radar.events import EventStoreError, accept_candidate, load_events, reject_candidate


class StibniteDOJTests(unittest.TestCase):
    def setUp(self):
        self.source = m.SourceDefinition(
            m.STIBNITE_DOJ_SOURCE_ID, "stibnite", "agency_page", "U.S. Department of Justice",
            m.STIBNITE_DOJ_URL, "weekly", "doj_metadata", 5, True,
        )
        self.now = dt.datetime(2026, 12, 23, 2, 18, 55, tzinfo=dt.UTC)
        # Reconstructed fixture from observed metadata, not archived original API bytes.
        self.row = {
            "uuid": "6f32867e-c157-4106-8d42-7658f63deb52",
            "date": "1780401600",
            "title": "Justice Department Secures Motion to Allow Continued Construction of Idaho Gold Mine "
                     "Critical to National Defense",
            "url": "https://www.justice.gov/opa/pr/"
                   "justice-department-secures-motion-allow-continued-construction-idaho-gold-mine-critical",
        }
        self.payload = {
            "metadata": {"responseInfo": {"status": 200}, "resultset": {"count": "1", "pagesize": "20", "page": 0},
                         "executionTime": 0.1},
            "results": [self.row],
        }

    def body(self, value=None):
        return json.dumps(self.payload if value is None else value).encode()

    def normalize(self, value=None, body=None, mime="application/json"):
        return m.semantic_content(
            self.body(value) if body is None else body, mime,
            source_id=self.source.source_id, fetched_at=self.now,
        )

    def test_metadata_semantics_and_valid_empty(self):
        observed = self.normalize()
        self.assertEqual(json.loads(observed)["results"], [self.row])
        variant = copy.deepcopy(self.payload)
        variant["metadata"]["executionTime"] = 0.2
        variant["metadata"]["resultset"]["pagesize"] = 20
        self.assertEqual(self.normalize(variant), observed)
        variant["results"] = []
        variant["metadata"]["resultset"]["count"] = "0"
        self.assertEqual(json.loads(self.normalize(variant))["results"], [])
        self.assertNotEqual(self.normalize(variant), observed)
        self.assertEqual(m.semantic_content(b'{"x": 1}', "application/json"), '{"x": 1}')

    def test_valid_reordering_and_changed_row(self):
        variant = copy.deepcopy(self.payload)
        other = dict(self.row, uuid="6f32867e-c157-4106-8d42-7658f63deb53", date="1780401601",
                     url=self.row["url"] + "-followup")
        variant["results"].append(other)
        variant["metadata"]["resultset"]["count"] = 2
        normalized = self.normalize(variant)
        self.assertNotEqual(normalized, self.normalize())
        variant["results"].reverse()
        self.assertEqual(self.normalize(variant), normalized)

    def test_bad_metadata_and_body(self):
        cases = [b"", b"{}", b"bad", b"\xff", b'{"x": NaN}', b'{"x": 1,"x": 2}',
                 b"x" * (m.STIBNITE_DOJ_MAX_BYTES + 1)]
        for key, value in (("count", "2"), ("count", "21"), ("page", 1), ("page", False),
                           ("pagesize", 50), ("count", True)):
            payload = copy.deepcopy(self.payload)
            payload["metadata"]["resultset"][key] = value
            cases.append(self.body(payload))
        payload = copy.deepcopy(self.payload)
        payload["metadata"]["responseInfo"]["status"] = 503
        cases.append(self.body(payload))
        payload = copy.deepcopy(self.payload)
        payload["metadata"]["executionTime"] = -1
        cases.append(self.body(payload))
        payload = copy.deepcopy(self.payload)
        payload["results"] = []
        cases.append(self.body(payload))
        for body in cases:
            with self.subTest(body=body[:40]), self.assertRaises(m.MonitoringError):
                self.normalize(body=body)
        with self.assertRaises(m.MonitoringError):
            self.normalize(mime="text/html")

    def test_bad_rows(self):
        for key, value in (
            ("date", "0"), ("date", "9999999999"), ("date", 1780401600),
            ("uuid", "00000000-0000-0000-0000-000000000000"), ("uuid", "bad"),
            ("uuid", self.row["uuid"].upper()), ("title", "Unrelated Idaho mine"),
            ("title", "<script>Idaho Gold Mine</script>"), ("title", "Idaho Gold Mine\nExtra"),
            ("url", "https://evil.example/opa/pr/idaho-gold-mine"),
            ("url", "https://www.justice.gov.evil.example/opa/pr/idaho-gold-mine"),
            ("url", "https://www.justice.gov@evil.example/opa/pr/idaho-gold-mine"),
            ("url", self.row["url"] + "?x=1"), ("url", self.row["url"] + "#x"),
            ("url", "http://www.justice.gov/opa/pr/idaho-gold-mine"),
            ("url", "https://www.justice.gov/opa/pr/../idaho-gold-mine"),
            ("url", "https://www.justice.gov/opa/pr/idaho%2Fgold-mine"),
        ):
            payload = copy.deepcopy(self.payload)
            payload["results"][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(m.MonitoringError):
                self.normalize(payload)
        payload = copy.deepcopy(self.payload)
        payload["results"].append(copy.deepcopy(self.row))
        payload["metadata"]["resultset"]["count"] = 2
        with self.assertRaises(m.MonitoringError):
            self.normalize(payload)
        payload["results"][1]["uuid"] = "6f32867e-c157-4106-8d42-7658f63deb53"
        with self.assertRaises(m.MonitoringError):
            self.normalize(payload)

    def fake_response(self, **kwargs):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = kwargs.get("status", 200)
        response.url = kwargs.get("url", m.STIBNITE_DOJ_URL)
        response.headers = {"Content-Type": kwargs.get("mime", "application/json")}
        response.read.return_value = kwargs.get("body", self.body())
        return response

    def test_direct_fetch_once_and_redirect_held(self):
        response = self.fake_response()
        with patch.object(m, "build_opener") as opener:
            opener.return_value.open.return_value = response
            result = m.fetch_document(self.source, fetched_at=self.now)
            self.assertEqual(result.redirect_count, 0)
            opener.assert_called_once()
            self.assertIsInstance(opener.call_args.args[0], m._DOJNoRedirect)
            opener.return_value.open.assert_called_once()
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, m.STIBNITE_DOJ_URL)
            self.assertEqual(request.get_header("Accept"), "application/json")
            response.read.assert_called_once_with(m.STIBNITE_DOJ_MAX_BYTES + 1)
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code), self.assertRaises(m.MonitoringError):
                m._DOJNoRedirect().redirect_request(None, None, code, "", {}, m.STIBNITE_DOJ_URL)

    def test_bad_source_and_response_no_retry(self):
        for source in (
            replace(self.source, source_id="src-0000000000000000"),
            replace(self.source, project_id="other"),
            replace(self.source, owner="Other owner"),
            replace(self.source, parser_strategy="rss"),
            replace(self.source, refresh_cadence="daily"),
            replace(self.source, source_id="src-0000000000000000", url="https://evil.example"),
        ):
            with patch.object(m, "build_opener") as opener, self.assertRaises(m.MonitoringError):
                m.fetch_document(source, fetched_at=self.now)
            opener.assert_not_called()
        for timeout in (0, 31, float("nan"), True):
            with patch.object(m, "build_opener") as opener, self.assertRaises(m.MonitoringError):
                m.fetch_document(self.source, fetched_at=self.now, timeout=timeout)
            opener.assert_not_called()
        for response in (
            self.fake_response(status=301), self.fake_response(url="https://evil.example"),
            self.fake_response(mime="text/html"), self.fake_response(body=b"{}"),
        ):
            with patch.object(m, "build_opener") as opener, self.assertRaises(m.MonitoringError):
                opener.return_value.open.return_value = response
                m.fetch_document(self.source, fetched_at=self.now)
            opener.return_value.open.assert_called_once()

    def test_no_archive_unbound_or_invalid_observation(self):
        document = m.FetchedDocument(self.body(), self.now, 200, m.STIBNITE_DOJ_URL,
                                     "application/json", "", "", 0)
        for mutation in (
            replace(document, redirect_count=None), replace(document, redirect_count=True),
            replace(document, redirect_count=1), replace(document, body=b"{}"),
            replace(document, http_status=200.0), replace(document, final_url="https://evil.example"),
        ):
            with patch.object(m, "_write_doj_archive") as archive, self.assertRaises(m.MonitoringError):
                m.record_observation(self.source, mutation, state_root="unused", archive_root="unused")
            archive.assert_not_called()

    def test_isolated_archive_and_audit(self):
        document = m.FetchedDocument(self.body(), self.now, 200, m.STIBNITE_DOJ_URL,
                                     "application/json", "", "", 0)
        with tempfile.TemporaryDirectory() as root:
            state, archive = Path(root) / "state", Path(root) / "archive"
            first = m.record_observation(self.source, document, state_root=state, archive_root=archive)
            self.assertEqual(first.change_kind, "baseline")
            self.assertIsNone(first.candidate_id)
            payload = copy.deepcopy(self.payload)
            payload["results"] = []
            payload["metadata"]["resultset"]["count"] = "0"
            updated = replace(document, body=self.body(payload), fetched_at=self.now + dt.timedelta(days=7))
            second = m.record_observation(self.source, updated, state_root=state, archive_root=archive)
            self.assertEqual(second.change_kind, "changed")
            candidate = m.load_candidate(state, second.candidate_id)
            self.assertEqual(candidate["status"], "pending_analyst_review")
            self.assertIn("publication index changed", candidate["change_summary"])
            self.assertEqual(m.audit_monitoring_state([self.source], state_root=state, archive_root=archive)
                             ["status"], "ready")
            files = sorted((state / "fetches" / self.source.source_id).glob("fetch-*.json"))
            record = json.loads(files[0].read_text())
            record["redirect_count"] = 1
            files[0].write_text(json.dumps(record))
            self.assertEqual(m.audit_monitoring_state([self.source], state_root=state, archive_root=archive)
                             ["status"], "not_ready")


    def test_doj_audit_holds_tampered_receipt_bindings(self):
        document = m.FetchedDocument(self.body(), self.now, 200, m.STIBNITE_DOJ_URL,
                                     "application/json", "", "", 0)
        with tempfile.TemporaryDirectory() as root:
            state, archive = Path(root) / "state", Path(root) / "archive"
            receipt = m.record_observation(self.source, document, state_root=state, archive_root=archive)
            path = state / "fetches" / self.source.source_id / f"{receipt.fetch_id}.json"
            original = json.loads(path.read_text())

            def status():
                return m.audit_monitoring_state([self.source], state_root=state, archive_root=archive)["status"]

            self.assertEqual(status(), "ready")
            other_archive = archive / "other-source" / "same-body.json"
            other_archive.parent.mkdir(parents=True)
            other_archive.write_bytes(document.body)
            for field, value in (
                ("fetched_at", "2026-12-24T02:18:55Z"),
                ("fetched_at", "2026-12-23T02:18:55+00:00"),
                ("fetch_id", "fetch-invented"),
                ("content_length", original["content_length"] - 1),
                ("content_length", float(original["content_length"])),
                ("archive_path", "other-source/same-body.json"),
                ("archive_path", "../other-source/same-body.json"),
                ("source_id", "src-0000000000000000"),
                ("http_status", 200.0),
                ("redirect_count", 1),
            ):
                with self.subTest(field=field, value=value):
                    path.write_text(json.dumps({**original, field: value}))
                    self.assertEqual(status(), "not_ready")
            path.write_text(json.dumps(original))
            wrong_path = path.with_name("fetch-invented.json")
            path.rename(wrong_path)
            self.assertEqual(status(), "not_ready")
            wrong_path.rename(path)
            self.assertEqual(status(), "ready")


    def test_doj_archive_media_type_and_safe_file_access(self):
        document = m.FetchedDocument(
            self.body(), self.now, 200, m.STIBNITE_DOJ_URL,
            'application/json; profile="text/html"', "", "", 0,
        )
        with tempfile.TemporaryDirectory() as root:
            state, archive = Path(root) / "state", Path(root) / "archive"
            receipt = m.record_observation(self.source, document, state_root=state, archive_root=archive)
            record_path = state / "fetches" / self.source.source_id / f"{receipt.fetch_id}.json"
            record = json.loads(record_path.read_text())
            file_path = archive / record["archive_path"]
            self.assertEqual(file_path.suffix, ".json")
            self.assertEqual(file_path.read_bytes(), document.body)

            def audit():
                return m.audit_monitoring_state([self.source], state_root=state, archive_root=archive)["status"]

            self.assertEqual(audit(), "ready")
            candidate = {
                "source_id": self.source.source_id,
                "evidence": {
                    f"{label}_{field}": record[key]
                    for label in ("previous", "current")
                    for field, key in (("archive_path", "archive_path"), ("content_sha256", "content_sha256"))
                },
            }
            m.verify_evidence(candidate, archive)
            with self.assertRaises(m.MonitoringError):
                m.verify_evidence({**candidate, "source_id": "src-0000000000000000"}, archive)
            self.assertFalse(m.record_observation(
                self.source, document, state_root=state, archive_root=archive,
            ).fetch_created)
            file_path.write_bytes(b"x" * (m.STIBNITE_DOJ_MAX_BYTES + 1))
            self.assertEqual(audit(), "not_ready")
            with self.assertRaises(m.MonitoringError):
                m.record_observation(self.source, document, state_root=state, archive_root=archive)
            file_path.write_bytes(document.body)
            target = Path(root) / "same-body.json"
            target.write_bytes(document.body)
            file_path.unlink()
            file_path.symlink_to(target)
            self.assertEqual(audit(), "not_ready")
            with self.assertRaises(m.MonitoringError):
                m.verify_evidence(candidate, archive)
            with self.assertRaises(m.MonitoringError):
                m.record_observation(self.source, document, state_root=state, archive_root=archive)
            file_path.unlink()
            file_path.write_bytes(document.body)
            source_dir = file_path.parent
            moved_source = archive / "real-source"
            source_dir.rename(moved_source)
            source_dir.symlink_to(moved_source, target_is_directory=True)
            self.assertEqual(audit(), "not_ready")
            with self.assertRaises(m.MonitoringError):
                m.record_observation(self.source, document, state_root=state, archive_root=archive)
            source_dir.unlink()
            moved_source.rename(source_dir)
            moved_archive = Path(root) / "real-archive"
            archive.rename(moved_archive)
            archive.symlink_to(moved_archive, target_is_directory=True)
            self.assertEqual(audit(), "not_ready")
            with self.assertRaises(m.MonitoringError):
                m.record_observation(self.source, document, state_root=state, archive_root=archive)
            archive.unlink()
            moved_archive.rename(archive)
            self.assertEqual(audit(), "ready")
            self.assertEqual(target.read_bytes(), document.body)


    def test_doj_cli_accept_and_file_event_replay_hold(self):
        previous = m.FetchedDocument(self.body(), self.now, 200, m.STIBNITE_DOJ_URL,
                                     "application/json", "", "", 0)
        empty = {"metadata": {
            "responseInfo": {"status": 200}, "resultset": {"count": "0", "pagesize": "20", "page": 0},
        }, "results": []}
        current = replace(previous, body=self.body(empty), fetched_at=self.now + dt.timedelta(days=7))
        with tempfile.TemporaryDirectory() as root:
            state, archive, events = Path(root) / "state", Path(root) / "archive", Path(root) / "events"
            m.record_observation(self.source, previous, state_root=state, archive_root=archive)
            outcome = m.record_observation(self.source, current, state_root=state, archive_root=archive)
            candidate_id = outcome.candidate_id
            self.assertIsNotNone(candidate_id)
            reviewed = current.fetched_at + dt.timedelta(days=1)
            with self.assertRaisesRegex(EventStoreError, "original-release verification"):
                accept_candidate(
                    state_root=state, events_root=events, archive_root=archive,
                    canonical_projects_path=Path(root) / "nonexistent.csv",
                    candidate_id=candidate_id, reviewer="analyst", event_date=reviewed.date(),
                    event_type="construction_start", direction="positive", severity=5,
                    summary="Unverified construction", why_it_matters="Unverified interpretation",
                    confidence="high", stage_after="construction", score_updates={"project_maturity": 5},
                    reviewed_at=reviewed,
                )
            self.assertFalse(events.exists())
            self.assertFalse((state / "decisions").exists())
            decision = reject_candidate(
                state_root=state, archive_root=archive, candidate_id=candidate_id,
                reviewer="analyst", reason="No material event verified", reviewed_at=reviewed,
            )
            self.assertEqual(decision["decision"], "rejected")
            self.assertFalse(events.exists())
            events.mkdir()
            record_path = events / "event-invented.json"
            candidate = m.load_candidate(state, candidate_id)
            for marker in (
                {"source_id": self.source.source_id},
                {"source_url": self.source.url},
                {"evidence": candidate["evidence"]},
            ):
                record_path.write_text(json.dumps({
                    "schema_version": "critical-minerals-radar.project-event.v1",
                    "event_id": "event-invented", "event_date": reviewed.date().isoformat(),
                    "detected_at": candidate["detected_at"], **marker,
                }))
                with self.assertRaisesRegex(EventStoreError, "original-release verification"):
                    load_events(events)


if __name__ == "__main__":
    unittest.main()
