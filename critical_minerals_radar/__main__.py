"""Command-line interface for deterministic seed normalization."""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

from .events import (
    accept_candidate,
    create_event_snapshot,
    reject_candidate,
    verify_event_snapshot,
)
from .monitoring import audit_monitoring_state, load_registry, monitor_registry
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

    monitor = subparsers.add_parser("monitor-sources", help="Fetch active pilot sources and detect changes.")
    monitor.add_argument("--registry", type=Path, default=Path("data/monitoring/source_registry.csv"))
    monitor.add_argument("--canonical-sources", type=Path, default=Path("data/normalized/sources.csv"))
    monitor.add_argument("--canonical-projects", type=Path, default=Path("data/normalized/projects.csv"))
    monitor.add_argument("--state-root", type=Path, default=Path("data/monitoring"))
    monitor.add_argument("--archive-root", type=Path, default=Path("artifacts/source_archive"))
    monitor.add_argument("--source-id", action="append", dest="source_ids")
    monitor.add_argument("--timeout", type=float, default=30.0)

    audit = subparsers.add_parser("audit-monitoring", help="Audit registry coverage and archived evidence integrity.")
    audit.add_argument("--registry", type=Path, default=Path("data/monitoring/source_registry.csv"))
    audit.add_argument("--canonical-sources", type=Path, default=Path("data/normalized/sources.csv"))
    audit.add_argument("--canonical-projects", type=Path, default=Path("data/normalized/projects.csv"))
    audit.add_argument("--state-root", type=Path, default=Path("data/monitoring"))
    audit.add_argument("--archive-root", type=Path, default=Path("artifacts/source_archive"))

    accept = subparsers.add_parser("accept-event", help="Promote one candidate into an accepted project event.")
    accept.add_argument("candidate_id")
    accept.add_argument("--reviewer", required=True)
    accept.add_argument("--event-date", type=_date, required=True)
    accept.add_argument("--event-type", required=True)
    accept.add_argument("--direction", required=True)
    accept.add_argument("--severity", type=int, required=True)
    accept.add_argument("--summary", required=True)
    accept.add_argument("--why-it-matters", required=True)
    accept.add_argument("--confidence", required=True)
    accept.add_argument("--stage-after", default="")
    for score_field in (
        "strategic-importance",
        "project-maturity",
        "momentum",
        "capital-strength",
        "bottleneck-impact",
    ):
        accept.add_argument(f"--{score_field}", type=int)
    accept.add_argument("--state-root", type=Path, default=Path("data/monitoring"))
    accept.add_argument("--events-root", type=Path, default=Path("data/events"))
    accept.add_argument("--archive-root", type=Path, default=Path("artifacts/source_archive"))
    accept.add_argument("--canonical-projects", type=Path, default=Path("data/normalized/projects.csv"))

    reject = subparsers.add_parser("reject-candidate", help="Record an immutable candidate rejection.")
    reject.add_argument("candidate_id")
    reject.add_argument("--reviewer", required=True)
    reject.add_argument("--reason", required=True)
    reject.add_argument("--state-root", type=Path, default=Path("data/monitoring"))
    reject.add_argument("--archive-root", type=Path, default=Path("artifacts/source_archive"))

    event_snapshot = subparsers.add_parser(
        "create-event-snapshot",
        help="Apply accepted events to the baseline and create a new immutable snapshot.",
    )
    event_snapshot.add_argument("--snapshot-date", type=_date, required=True)
    event_snapshot.add_argument("--seed", type=Path, default=Path("data/projects_seed.csv"))
    event_snapshot.add_argument("--baseline", type=Path, default=Path("snapshots/2026-08-31"))
    event_snapshot.add_argument("--registry", type=Path, default=Path("data/monitoring/source_registry.csv"))
    event_snapshot.add_argument("--events-root", type=Path, default=Path("data/events"))
    event_snapshot.add_argument("--archive-root", type=Path, default=Path("artifacts/source_archive"))
    event_snapshot.add_argument("--snapshot-root", type=Path, default=Path("snapshots"))

    verify_event = subparsers.add_parser("verify-event-snapshot", help="Verify an event-adjusted snapshot.")
    verify_event.add_argument("snapshot_dir", type=Path)
    verify_event.add_argument("--baseline", type=Path, default=Path("snapshots/2026-08-31"))
    verify_event.add_argument("--archive-root", type=Path, default=Path("artifacts/source_archive"))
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

    if args.command == "verify-snapshot":
        result = verify_snapshot(args.snapshot_dir)
        print(json.dumps(result, sort_keys=True))
        return

    if args.command == "monitor-sources":
        registry = load_registry(
            args.registry,
            canonical_sources_path=args.canonical_sources,
            canonical_projects_path=args.canonical_projects,
        )
        result = monitor_registry(
            registry,
            state_root=args.state_root,
            archive_root=args.archive_root,
            source_ids=set(args.source_ids) if args.source_ids else None,
            timeout=args.timeout,
        )
        print(json.dumps(result, sort_keys=True))
        if result["errors"]:
            raise SystemExit(1)
        return

    if args.command == "audit-monitoring":
        registry = load_registry(
            args.registry,
            canonical_sources_path=args.canonical_sources,
            canonical_projects_path=args.canonical_projects,
        )
        result = audit_monitoring_state(
            registry,
            state_root=args.state_root,
            archive_root=args.archive_root,
        )
        print(json.dumps(result, sort_keys=True))
        if result["status"] != "ready":
            raise SystemExit(1)
        return

    if args.command == "accept-event":
        score_updates = {
            field: value
            for field, value in {
                "strategic_importance": args.strategic_importance,
                "project_maturity": args.project_maturity,
                "momentum": args.momentum,
                "capital_strength": args.capital_strength,
                "bottleneck_impact": args.bottleneck_impact,
            }.items()
            if value is not None
        }
        result = accept_candidate(
            state_root=args.state_root,
            events_root=args.events_root,
            archive_root=args.archive_root,
            canonical_projects_path=args.canonical_projects,
            candidate_id=args.candidate_id,
            reviewer=args.reviewer,
            event_date=args.event_date,
            event_type=args.event_type,
            direction=args.direction,
            severity=args.severity,
            summary=args.summary,
            why_it_matters=args.why_it_matters,
            confidence=args.confidence,
            stage_after=args.stage_after,
            score_updates=score_updates,
        )
        print(json.dumps({"status": "accepted", "event_id": result["event_id"]}, sort_keys=True))
        return

    if args.command == "reject-candidate":
        result = reject_candidate(
            state_root=args.state_root,
            archive_root=args.archive_root,
            candidate_id=args.candidate_id,
            reviewer=args.reviewer,
            reason=args.reason,
        )
        print(json.dumps({"status": "rejected", "decision_id": result["decision_id"]}, sort_keys=True))
        return

    if args.command == "create-event-snapshot":
        created = create_event_snapshot(
            seed_path=args.seed,
            baseline_snapshot_dir=args.baseline,
            registry_path=args.registry,
            events_root=args.events_root,
            archive_root=args.archive_root,
            snapshot_root=args.snapshot_root,
            snapshot_date=args.snapshot_date,
        )
        print(json.dumps({"status": "verified", "snapshot_created": created}, sort_keys=True))
        return

    result = verify_event_snapshot(
        args.snapshot_dir,
        baseline_snapshot_dir=args.baseline,
        archive_root=args.archive_root,
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
