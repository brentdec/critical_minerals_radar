"""Command-line interface for deterministic seed normalization."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

from .normalization import (
    create_snapshot,
    normalize_seed,
    verify_normalized_universe,
    verify_snapshot,
    write_normalized_universe,
)


def _date(value: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected an ISO date in YYYY-MM-DD form.") from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="critical-minerals-radar")
    subparsers = parser.add_subparsers(dest="command", required=True)

    normalize = subparsers.add_parser("normalize", help="Build the canonical tables from the seed CSV.")
    normalize.add_argument("--source", type=Path, default=Path("data/projects_seed.csv"))
    normalize.add_argument("--output-dir", type=Path, default=Path("data/normalized"))
    normalize.add_argument("--snapshot-date", type=_date)
    normalize.add_argument("--snapshot-root", type=Path, default=Path("snapshots"))

    check = subparsers.add_parser("check", help="Verify canonical tables against the current seed CSV.")
    check.add_argument("--source", type=Path, default=Path("data/projects_seed.csv"))
    check.add_argument("--output-dir", type=Path, default=Path("data/normalized"))
    check.add_argument("--as-of", type=_date)
    check.add_argument("--snapshot-dir", type=Path)

    verify = subparsers.add_parser("verify-snapshot", help="Verify an immutable snapshot and all checksums.")
    verify.add_argument("snapshot_dir", type=Path)
    return parser


def main() -> None:
    args = _parser().parse_args()
    if args.command == "normalize":
        universe = normalize_seed(args.source, as_of_date=args.snapshot_date)
        write_normalized_universe(universe, args.output_dir)
        snapshot_created = None
        if args.snapshot_date:
            snapshot_created = create_snapshot(universe, args.snapshot_root, args.snapshot_date)
        print(
            json.dumps(
                {
                    "status": universe.quality_report["status"],
                    "projects": len(universe.tables["projects.csv"]),
                    "output_dir": str(args.output_dir),
                    "snapshot_created": snapshot_created,
                },
                sort_keys=True,
            )
        )
        return

    if args.command == "check":
        universe = normalize_seed(args.source, as_of_date=args.as_of)
        verify_normalized_universe(universe, args.output_dir)
        if args.snapshot_dir:
            verify_snapshot(args.snapshot_dir)
        print(json.dumps({"status": "verified", "projects": len(universe.tables["projects.csv"])}, sort_keys=True))
        return

    result = verify_snapshot(args.snapshot_dir)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

