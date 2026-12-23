"""Synthetic interrupted-writer regressions; no source acquisition or canonical changes."""
from __future__ import annotations

import datetime as dt
import json
import multiprocessing
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from critical_minerals_radar import monitoring as m


class SourceWriterRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.archive = self.root / "archive"
        self.source = m.SourceDefinition(
            "src-0123456789abcdef", "stibnite", "company_project_page", "Fixture",
            "https://example.test/project", "weekly", "html", 4, True,
        )
        self.now = dt.datetime(2026, 12, 20, 12, tzinfo=dt.UTC)

    def document(self, content, offset):
        return m.FetchedDocument(
            f"<html><body>{content}</body></html>".encode(), self.now + dt.timedelta(seconds=offset),
            200, self.source.url, "text/html", "", "",
        )

    def observe(self, content, offset):
        return m.record_observation(
            self.source, self.document(content, offset), state_root=self.state, archive_root=self.archive,
        )

    def audit(self):
        return m.audit_monitoring_state([self.source], state_root=self.state, archive_root=self.archive)

    def interrupt_change(self):
        self.observe("baseline", 0)
        writer = m._write_immutable_json

        def fault(path, payload):
            if path.parent.name == "candidates":
                raise RuntimeError("Synthetic interruption")
            return writer(path, payload)

        with patch.object(m, "_write_immutable_json", fault), self.assertRaises(RuntimeError):
            self.observe("changed", 1)
        self.assertEqual(len(list((self.state / "fetches" / self.source.source_id).glob("fetch-*.json"))), 2)
        self.assertFalse(list((self.state / "candidates").glob("candidate-*.json")))

    def test_interruption_detected_then_exact_recovery_before_next_unchanged(self):
        self.interrupt_change()
        self.assertEqual(self.audit()["status"], "not_ready")
        self.assertFalse(list((self.state / "candidates").glob("candidate-*.json")))
        result = self.observe("changed", 2)
        self.assertEqual((result.change_kind, result.reconciled_candidates), ("unchanged", 1))
        candidate_path, = (self.state / "candidates").glob("candidate-*.json")
        candidate = json.loads(candidate_path.read_text())
        expected = (self.now + dt.timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
        self.assertEqual(candidate["detected_at"], expected)
        m.verify_evidence(candidate, self.archive)
        exact = candidate_path.read_bytes()
        self.assertEqual(self.audit()["status"], "ready")
        self.assertEqual(self.observe("changed", 3).reconciled_candidates, 0)
        self.assertEqual(candidate_path.read_bytes(), exact)

    def test_recovery_precedes_fetch_even_when_fetch_fails(self):
        self.interrupt_change()
        pending = []

        def fail(*args, **kwargs):
            pending.append(len(list((self.state / "candidates").glob("candidate-*.json"))))
            raise m.MonitoringError("Synthetic unavailable source")

        run = m.monitor_registry(
            [self.source], state_root=self.state, archive_root=self.archive,
            fetched_at=self.now + dt.timedelta(seconds=2), fetcher=fail,
        )
        self.assertEqual((run["successful"], run["errors"], run["reconciled_candidates"]), (0, 1, 1))
        self.assertEqual(pending, [1])
        self.assertEqual(self.audit()["status"], "ready")  # historical coverage, never freshness

    def test_missing_changed_archive_holds_before_fetch(self):
        self.interrupt_change()
        rows = [json.loads(p.read_text()) for p in (self.state / "fetches" / self.source.source_id).glob("*.json")]
        changed = next(row for row in rows if row["change_kind"] == "changed")
        (self.archive / changed["archive_path"]).unlink()
        calls = []
        run = m.monitor_registry(
            [self.source], state_root=self.state, archive_root=self.archive,
            fetched_at=self.now + dt.timedelta(seconds=2), fetcher=lambda *a, **k: calls.append(True),
        )
        self.assertEqual(calls, [])
        self.assertEqual((run["successful"], run["errors"]), (0, 1))
        self.assertEqual(self.audit()["status"], "not_ready")

    def test_same_second_conflict_held_and_historical_exact_replay(self):
        initial = self.observe("baseline", 0)
        self.observe("changed", 1)
        with self.assertRaises(m.MonitoringError):
            self.observe("conflicting", 1)
        result = self.observe("baseline", 0)
        self.assertEqual(result.fetch_id, initial.fetch_id)
        self.assertFalse(result.fetch_created)
        self.assertEqual(self.audit()["status"], "ready")

    def test_repeated_semantic_transition_keeps_first_immutable_candidate(self):
        self.observe("baseline", 0)
        first = self.observe("changed", 1)
        self.observe("baseline", 2)
        second = self.observe("changed", 3)
        self.assertEqual(first.candidate_id, second.candidate_id)
        self.assertFalse(second.candidate_created)
        self.assertEqual(self.audit()["candidate_records"], 2)
        self.assertEqual(self.audit()["status"], "ready")

    def test_lease_contention_blocks_fetch(self):
        calls = []
        with m._source_writer_lease(self.state, self.source):
            run = m.monitor_registry(
                [self.source], state_root=self.state, archive_root=self.archive,
                fetched_at=self.now, fetcher=lambda *a, **k: calls.append(True),
            )
        self.assertEqual(calls, [])
        self.assertEqual((run["successful"], run["errors"]), (0, 1))

    def test_corrupt_prior_chain_prevents_recovery(self):
        self.interrupt_change()
        rows = list((self.state / "fetches" / self.source.source_id).glob("*.json"))
        changed_path = next(p for p in rows if json.loads(p.read_text())["change_kind"] == "changed")
        corrupt = json.loads(changed_path.read_text())
        corrupt["previous_fetch_id"] = "unbound"
        changed_path.write_text(json.dumps(corrupt))
        with self.assertRaises(m.MonitoringError):
            self.observe("changed", 2)
        self.assertEqual(self.audit()["status"], "not_ready")

    def test_interrupted_staged_publication_leaves_no_partial_canonical_leaf(self):
        path = self.root / "record.json"
        with patch.object(m.os, "link", side_effect=OSError("interrupted")), self.assertRaises(m.MonitoringError):
            m._write_immutable_bytes(path, b"complete bytes")
        self.assertFalse(path.exists())
        self.assertTrue(m._write_immutable_bytes(path, b"complete bytes"))
        self.assertFalse(m._write_immutable_bytes(path, b"complete bytes"))
        with self.assertRaises(m.MonitoringError):
            m._write_immutable_bytes(path, b"conflicting bytes")
        self.assertEqual(path.read_bytes(), b"complete bytes")

    def test_actual_process_death_releases_lease_and_recovers_exact_candidate(self):
        self.observe("baseline", 0)
        def interrupted_writer():
            original = m._write_immutable_json
            def crash(path, payload):
                if path.parent.name == "candidates":
                    os._exit(73)  # Intentional fixture process termination, no cleanup.
                return original(path, payload)
            with patch.object(m, "_write_immutable_json", crash):
                self.observe("changed", 1)

        process = multiprocessing.get_context("fork").Process(target=interrupted_writer)
        process.start()
        process.join(timeout=10)
        if process.is_alive():
            process.kill()
            process.join(timeout=10)
            self.fail("Fixture writer did not terminate")
        self.assertEqual(process.exitcode, 73)
        self.assertEqual(self.audit()["status"], "not_ready")
        result = self.observe("changed", 2)
        self.assertEqual((result.change_kind, result.reconciled_candidates), ("unchanged", 1))
        self.assertEqual(self.audit()["status"], "ready")

    def test_process_death_before_link_leaves_staging_only(self):
        path = self.root / "receipt.json"
        def interrupted_writer():
            with patch.object(m.os, "link", side_effect=lambda *a, **k: os._exit(74)):
                m._write_immutable_bytes(path, b"complete bytes")

        process = multiprocessing.get_context("fork").Process(target=interrupted_writer)
        process.start()
        process.join(timeout=10)
        if process.is_alive():
            process.kill()
            process.join(timeout=10)
            self.fail("Fixture writer did not terminate")
        self.assertEqual(process.exitcode, 74)
        self.assertFalse(path.exists())
        self.assertEqual(len(list(self.root.glob(".stage-*"))), 1)
        self.assertTrue(m._write_immutable_bytes(path, b"complete bytes"))
        self.assertEqual(path.read_bytes(), b"complete bytes")

    def test_projection_snapshot_hash_holds_unpaired_and_changes_after_recovery(self):
        self.observe("baseline", 0)
        first = m.candidate_projection_snapshot([self.source], state_root=self.state)
        writer = m._write_immutable_json
        def fault(path, payload):
            if path.parent.name == "candidates":
                raise RuntimeError("Synthetic interruption")
            return writer(path, payload)
        with patch.object(m, "_write_immutable_json", fault), self.assertRaises(RuntimeError):
            self.observe("changed", 1)
        with self.assertRaises(m.MonitoringError):
            m.candidate_projection_snapshot([self.source], state_root=self.state)
        self.observe("changed", 2)
        second = m.candidate_projection_snapshot([self.source], state_root=self.state)
        self.assertNotEqual(first, second)
        self.assertEqual(second, m.candidate_projection_snapshot([self.source], state_root=self.state))
        orphan = self.state / "candidates" / "candidate-invalid.json"
        orphan.write_text("{}")
        with self.assertRaises(m.MonitoringError):
            m.candidate_projection_snapshot([self.source], state_root=self.state)

    def test_doj_recovery_refuses_noncanonical_receipt_identity(self):
        source = m.SourceDefinition(
            m.STIBNITE_DOJ_SOURCE_ID, "stibnite", "agency_page", "U.S. Department of Justice",
            m.STIBNITE_DOJ_URL, "weekly", "doj_metadata", 5, True,
        )
        row = {
            "uuid": "6f32867e-c157-4106-8d42-7658f63deb52", "date": "1780401600",
            "title": "Justice Department Secures Motion to Allow Continued Construction of Idaho Gold Mine "
                     "Critical to National Defense",
            "url": "https://www.justice.gov/opa/pr/"
                   "justice-department-secures-motion-allow-continued-construction-idaho-gold-mine-critical",
        }

        def document(offset, rows):
            payload = {
                "metadata": {"responseInfo": {"status": 200}, "resultset": {
                    "count": str(len(rows)), "pagesize": "20", "page": 0,
                }},
                "results": rows,
            }
            return m.FetchedDocument(
                json.dumps(payload).encode(), self.now + dt.timedelta(seconds=offset),
                200, source.url, "application/json", "", "", 0,
            )

        def observe(offset, rows):
            return m.record_observation(
                source, document(offset, rows), state_root=self.state, archive_root=self.archive,
            )

        observe(0, [row])
        original = m._write_immutable_json
        def interrupt(path, payload):
            if path.parent.name == "candidates":
                raise RuntimeError("Synthetic interruption")
            return original(path, payload)
        with patch.object(m, "_write_immutable_json", interrupt), self.assertRaises(RuntimeError):
            observe(1, [])
        receipts = list((self.state / "fetches" / source.source_id).glob("*.json"))
        current = next(p for p in receipts if json.loads(p.read_text())["change_kind"] == "changed")
        exact = current.read_bytes()
        for field, value in [
            ("http_status", 201), ("redirect_count", False), ("redirect_count", 0.0),
            ("final_url", "https://www.justice.gov/other"), ("requested_url", "https://www.justice.gov/other"),
            ("content_type", "text/html"), ("archive_path", "../wrong.json"), ("content_length", True),
        ]:
            with self.subTest(field=field, value=value):
                record = json.loads(exact)
                record[field] = value
                current.write_text(json.dumps(record))
                calls = []
                result = m.monitor_registry(
                    [source], state_root=self.state, archive_root=self.archive,
                    fetched_at=self.now + dt.timedelta(seconds=2), fetcher=lambda *a, **k: calls.append(True),
                )
                self.assertEqual(calls, [])
                self.assertEqual((result["successful"], result["errors"]), (0, 1))
                self.assertFalse(list((self.state / "candidates").glob("candidate-*.json")))
                self.assertEqual(m.audit_monitoring_state(
                    [source], state_root=self.state, archive_root=self.archive,
                )["status"], "not_ready")
                current.write_bytes(exact)
        self.assertEqual(observe(2, []).reconciled_candidates, 1)

    def test_projection_rejects_unbound_path_before_any_second_read(self):
        self.observe("baseline", 0)
        self.observe("changed", 1)
        for directory, prefix in (
            (self.state / "fetches" / self.source.source_id, "fetch-"),
            (self.state / "candidates", "candidate-"),
        ):
            with self.subTest(directory=prefix):
                original_path = next(directory.glob(prefix + "*.json"))
                original = original_path.read_bytes()
                rogue = directory / (prefix + "f" * 24 + ".json")
                reconcile = m._reconcile_source_candidates
                read = m._read_bounded_receipt_bytes
                seen = []

                def replace_after_reconcile(*args, **kwargs):
                    result = reconcile(*args, **kwargs)
                    original_path.unlink()
                    rogue.write_bytes(b"private unbound synthetic fixture")
                    return result

                def guarded(path):
                    seen.append(path)
                    self.assertNotEqual(path, rogue, "Unbound path was read")
                    return read(path)

                with (
                    patch.object(m, "_reconcile_source_candidates", replace_after_reconcile),
                    patch.object(m, "_read_bounded_receipt_bytes", guarded),
                    self.assertRaisesRegex(m.MonitoringError, "unbound"),
                ):
                    m.candidate_projection_snapshot([self.source], state_root=self.state)
                self.assertNotIn(rogue, seen)
                rogue.unlink()
                original_path.write_bytes(original)

    def test_bounded_receipt_reader_refuses_unsafe_leaf_or_parent_without_read(self):
        outside = self.root / "outside"
        outside.mkdir()
        regular = outside / "receipt.json"
        regular.write_bytes(b"synthetic")
        too_large = self.root / "oversized.json"
        too_large.write_bytes(b"x" * (m.MAX_RECEIPT_BYTES + 1))
        linked_leaf = self.root / "linked.json"
        linked_leaf.symlink_to(regular)
        linked_parent = self.root / "linked-parent"
        linked_parent.symlink_to(outside, target_is_directory=True)
        empty = self.root / "empty.json"
        empty.touch()
        for path in (too_large, linked_leaf, linked_parent / "receipt.json", outside, empty):
            with (
                self.subTest(path=path.name),
                patch.object(m.os, "fdopen", side_effect=AssertionError("Unsafe bytes were read")),
                self.assertRaises(m.MonitoringError),
            ):
                m._read_bounded_receipt_bytes(path)
        self.assertEqual(m._read_bounded_receipt_bytes(regular), b"synthetic")
        exact_cap = self.root / "exact-cap.json"
        exact_cap.write_bytes(b"x" * m.MAX_RECEIPT_BYTES)
        self.assertEqual(len(m._read_bounded_receipt_bytes(exact_cap)), m.MAX_RECEIPT_BYTES)

    def test_projection_detects_bound_receipt_change_between_reads(self):
        self.observe("baseline", 0)
        receipt, = (self.state / "fetches" / self.source.source_id).glob("*.json")
        reconcile = m._reconcile_source_candidates

        def change_after_reconcile(*args, **kwargs):
            result = reconcile(*args, **kwargs)
            row = json.loads(receipt.read_bytes())
            row["etag"] = "changed in second traversal"
            receipt.write_text(json.dumps(row))
            return result

        with (
            patch.object(m, "_reconcile_source_candidates", change_after_reconcile),
            self.assertRaisesRegex(m.MonitoringError, "changed during inventory"),
        ):
            m.candidate_projection_snapshot([self.source], state_root=self.state)
