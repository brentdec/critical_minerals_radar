from __future__ import annotations

import csv
import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

from critical_minerals_radar.normalization import (
    NormalizationError,
    SnapshotIntegrityError,
    create_snapshot,
    normalize_seed,
    verify_normalized_universe,
    verify_snapshot,
)

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data" / "projects_seed.csv"
NORMALIZED = ROOT / "data" / "normalized"
FIRST_SNAPSHOT = ROOT / "snapshots" / "2026-08-31"
SNAPSHOT_DATE = dt.date(2026, 8, 31)


class SeedNormalizationTests(unittest.TestCase):
    def test_seed_normalizes_to_expected_grains(self) -> None:
        universe = normalize_seed(SOURCE, as_of_date=SNAPSHOT_DATE)

        self.assertEqual(len(universe.tables["projects.csv"]), 30)
        self.assertEqual(len(universe.tables["project_materials.csv"]), 57)
        self.assertEqual(len(universe.tables["project_signals.csv"]), 30)
        self.assertEqual(len(universe.tables["sources.csv"]), 58)
        self.assertEqual(len(universe.tables["project_source_links.csv"]), 60)
        self.assertEqual(len(universe.tables["project_watch_triggers.csv"]), 133)
        self.assertEqual(universe.quality_report["status"], "ready_with_warnings")
        self.assertEqual(
            {warning["code"] for warning in universe.quality_report["warnings"]},
            {"duplicate_source_roles", "operator_identity_unresolved"},
        )

    def test_project_snapshot_rows_have_stable_unique_keys_and_hashes(self) -> None:
        universe = normalize_seed(SOURCE, as_of_date=SNAPSHOT_DATE)
        first = universe.project_snapshot_rows(SNAPSHOT_DATE)
        second = universe.project_snapshot_rows(SNAPSHOT_DATE)

        self.assertEqual(first, second)
        self.assertEqual(len(first), 30)
        self.assertEqual(len({row["snapshot_id"] for row in first}), 30)
        self.assertTrue(all(len(row["row_hash"]) == 64 for row in first))

    def test_invalid_score_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "projects_seed.csv"
            with SOURCE.open(newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
            rows[0]["overall_priority"] = "99"
            with source.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=rows[0].keys())
                writer.writeheader()
                writer.writerows(rows)

            with self.assertRaisesRegex(NormalizationError, "expected 100"):
                normalize_seed(source, as_of_date=SNAPSHOT_DATE)

    def test_existing_snapshot_is_verified_and_never_rewritten(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "projects_seed.csv"
            shutil.copyfile(SOURCE, source)
            universe = normalize_seed(source, as_of_date=SNAPSHOT_DATE)

            self.assertTrue(create_snapshot(universe, root / "snapshots", SNAPSHOT_DATE))
            manifest_before = (root / "snapshots" / "2026-08-31" / "manifest.json").read_bytes()
            self.assertFalse(create_snapshot(universe, root / "snapshots", SNAPSHOT_DATE))
            self.assertEqual(
                manifest_before,
                (root / "snapshots" / "2026-08-31" / "manifest.json").read_bytes(),
            )

            source.write_bytes(source.read_bytes() + b"\n")
            changed = normalize_seed(source, as_of_date=SNAPSHOT_DATE)
            with self.assertRaises(SnapshotIntegrityError):
                create_snapshot(changed, root / "snapshots", SNAPSHOT_DATE)

    def test_committed_normalized_tables_match_the_seed(self) -> None:
        universe = normalize_seed(SOURCE, as_of_date=SNAPSHOT_DATE)
        verify_normalized_universe(universe, NORMALIZED)

    def test_committed_first_snapshot_verifies(self) -> None:
        result = verify_snapshot(FIRST_SNAPSHOT)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["projects"], 30)


if __name__ == "__main__":
    unittest.main()
