import csv
import hashlib
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.events.models import CandidateDecision, ProjectEvent, ProjectSnapshot, SnapshotBatch
from apps.ingestion.models import CandidateEvent, ProjectSourceLink, Source, SourceFetch, SourceMonitor
from apps.projects.models import Project, ProjectMaterial, ProjectSignal, ProjectWatchTrigger
from critical_minerals_radar.monitoring import MonitoringError, audit_monitoring_state, load_registry
from critical_minerals_radar.normalization import SnapshotIntegrityError, verify_snapshot


class Command(BaseCommand):
    help = "Check database connectivity, migrations, source files, and imported baseline counts."

    def add_arguments(self, parser):
        parser.add_argument("--format", choices=("text", "json"), default="text")
        parser.add_argument("--require-data", action="store_true", help="Fail if the baseline has not been imported.")

    def handle(self, *args, **options):
        errors: list[str] = []
        warnings: list[str] = []
        root = Path(settings.BASE_DIR)

        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()

        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
        if pending:
            errors.append(f"{len(pending)} migration(s) are pending")

        required_files = [
            "data/normalized/projects.csv",
            "data/monitoring/source_registry.csv",
            "snapshots/2026-08-31/manifest.json",
        ]
        missing = [relative for relative in required_files if not (root / relative).is_file()]
        if missing:
            errors.append(f"missing source files: {', '.join(missing)}")
        else:
            try:
                verify_snapshot(root / "snapshots/2026-08-31")
            except SnapshotIntegrityError as exc:
                errors.append(f"baseline snapshot integrity failed: {exc}")
            try:
                definitions = load_registry(
                    root / "data/monitoring/source_registry.csv",
                    canonical_sources_path=root / "data/normalized/sources.csv",
                    canonical_projects_path=root / "data/normalized/projects.csv",
                )
                monitoring = audit_monitoring_state(
                    definitions,
                    state_root=root / "data/monitoring",
                    archive_root=root / "artifacts/source_archive",
                )
                if monitoring["status"] != "ready":
                    errors.append(f"monitoring evidence audit failed: {monitoring['audit_errors']}")
            except MonitoringError as exc:
                errors.append(f"monitoring evidence audit failed: {exc}")

        counts = {
            "projects": Project.objects.count(),
            "project_materials": ProjectMaterial.objects.count(),
            "project_signals": ProjectSignal.objects.count(),
            "project_watch_triggers": ProjectWatchTrigger.objects.count(),
            "sources": Source.objects.count(),
            "project_source_links": ProjectSourceLink.objects.count(),
            "source_monitors": SourceMonitor.objects.count(),
            "source_fetches": SourceFetch.objects.count(),
            "candidate_events": CandidateEvent.objects.count(),
            "candidate_decisions": CandidateDecision.objects.count(),
            "project_events": ProjectEvent.objects.count(),
            "project_snapshots": ProjectSnapshot.objects.count(),
            "file_import_snapshots": ProjectSnapshot.objects.filter(
                origin=ProjectSnapshot.Origin.FILE_IMPORT
            ).count(),
            "analyst_review_snapshots": ProjectSnapshot.objects.filter(
                origin=ProjectSnapshot.Origin.ANALYST_REVIEW
            ).count(),
            "snapshot_batches": SnapshotBatch.objects.count(),
        }
        expected = self._expected_counts(root) if not missing else {}
        if counts["projects"] == 0:
            message = "baseline data is not imported; run python manage.py bootstrap_data"
            (errors if options["require_data"] else warnings).append(message)
        else:
            exact_keys = {
                "projects",
                "project_materials",
                "project_signals",
                "project_watch_triggers",
                "sources",
                "project_source_links",
                "source_monitors",
                "source_fetches",
                "candidate_events",
                "file_import_snapshots",
            }
            mismatches = [
                f"{key}={counts[key]} (expected {value})"
                for key, value in expected.items()
                if key in exact_keys and counts[key] != value
            ]
            mismatches.extend(
                f"{key}={counts[key]} (expected at least {expected[key]})"
                for key in ("candidate_decisions", "project_events")
                if counts[key] < expected[key]
            )
            if mismatches:
                errors.append("baseline count mismatch: " + ", ".join(mismatches))

            batch_errors = self._snapshot_batch_errors()
            if batch_errors:
                errors.append(
                    "analyst snapshot batch integrity failed: " + "; ".join(batch_errors)
                )
            expected_total_snapshots = expected["file_import_snapshots"] + sum(
                SnapshotBatch.objects.values_list("project_count", flat=True)
            )
            if counts["project_snapshots"] != expected_total_snapshots:
                errors.append(
                    "snapshot count mismatch: "
                    f"project_snapshots={counts['project_snapshots']} "
                    f"(expected {expected_total_snapshots})"
                )

        payload = {
            "status": "error" if errors else "ready_with_warnings" if warnings else "ready",
            "database": connection.vendor,
            "counts": counts,
            "errors": errors,
            "warnings": warnings,
        }
        if options["format"] == "json":
            self.stdout.write(json.dumps(payload, sort_keys=True))
        else:
            self.stdout.write(f"Status: {payload['status']}")
            self.stdout.write(f"Database: {connection.vendor}")
            for key, value in counts.items():
                self.stdout.write(f"  {key}: {value}")
            for warning in warnings:
                self.stdout.write(self.style.WARNING(f"Warning: {warning}"))
            for error in errors:
                self.stdout.write(self.style.ERROR(f"Error: {error}"))
        if errors:
            raise CommandError("Doctor checks failed.")

    @staticmethod
    def _expected_counts(root: Path) -> dict[str, int]:
        normalized = root / "data/normalized"
        source_ids = {
            row["source_id"] for row in Command._csv_rows(normalized / "sources.csv")
        }
        source_ids.update(
            row["source_id"]
            for row in Command._csv_rows(root / "data/monitoring/source_registry.csv")
        )
        snapshot_rows = 0
        for directory in (root / "snapshots").iterdir():
            if not directory.is_dir():
                continue
            path = directory / "normalized/project_snapshots.csv"
            if not path.is_file():
                path = directory / "project_snapshots.csv"
            if path.is_file():
                snapshot_rows += len(Command._csv_rows(path))
        monitoring_root = root / "data/monitoring"
        return {
            "projects": len(Command._csv_rows(normalized / "projects.csv")),
            "project_materials": len(Command._csv_rows(normalized / "project_materials.csv")),
            "project_signals": len(Command._csv_rows(normalized / "project_signals.csv")),
            "project_watch_triggers": len(Command._csv_rows(normalized / "project_watch_triggers.csv")),
            "sources": len(source_ids),
            "project_source_links": len(Command._csv_rows(normalized / "project_source_links.csv")),
            "source_monitors": len(Command._csv_rows(monitoring_root / "source_registry.csv")),
            "source_fetches": len(list((monitoring_root / "fetches").glob("*/fetch-*.json"))),
            "candidate_events": len(list((monitoring_root / "candidates").glob("candidate-*.json"))),
            "candidate_decisions": len(list((monitoring_root / "decisions").glob("candidate-*.json"))),
            "project_events": len(list((root / "data/events").glob("event-*.json"))),
            "file_import_snapshots": snapshot_rows,
        }

    @staticmethod
    def _csv_rows(path: Path) -> list[dict[str, str]]:
        with path.open(newline="", encoding="utf-8") as handle:
            return list(csv.DictReader(handle))

    @staticmethod
    def _snapshot_batch_errors() -> list[str]:
        errors: list[str] = []
        for batch in SnapshotBatch.objects.prefetch_related("snapshots__project"):
            snapshots = sorted(batch.snapshots.all(), key=lambda snapshot: snapshot.project_id)
            if len(snapshots) != batch.project_count:
                errors.append(
                    f"{batch.batch_id} has {len(snapshots)} rows; expected {batch.project_count}"
                )
                continue
            for snapshot in snapshots:
                state = {
                    "project_id": snapshot.project_id,
                    "snapshot_date": snapshot.snapshot_date.isoformat(),
                    "stage": snapshot.stage,
                    "scores": snapshot.scores,
                    "known_bottlenecks": snapshot.known_bottlenecks,
                    "latest_signal_id": snapshot.latest_signal_id or "",
                    "latest_event_id": snapshot.latest_event_id or "",
                }
                expected_row_hash = hashlib.sha256(
                    json.dumps(
                        state,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
                if (
                    snapshot.origin != ProjectSnapshot.Origin.ANALYST_REVIEW
                    or snapshot.snapshot_date != batch.snapshot_date
                    or snapshot.row_hash != expected_row_hash
                    or snapshot.source_manifest_sha256 != batch.manifest_sha256
                ):
                    errors.append(f"{batch.batch_id}/{snapshot.project_id} has inconsistent state")
            manifest = {
                "schema_version": batch.schema_version,
                "snapshot_date": batch.snapshot_date.isoformat(),
                "trigger_event_id": batch.trigger_event_id,
                "rows": [
                    {"project_id": snapshot.project_id, "row_hash": snapshot.row_hash}
                    for snapshot in snapshots
                ],
            }
            expected_manifest = hashlib.sha256(
                json.dumps(
                    manifest,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            if batch.manifest_sha256 != expected_manifest:
                errors.append(f"{batch.batch_id} has an invalid manifest hash")
        return errors
