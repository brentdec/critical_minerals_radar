import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.ingestion.services.bootstrap import BootstrapDataError, bootstrap_repository


class Command(BaseCommand):
    help = "Idempotently import normalized repository data and preserved evidence into Django."

    def add_arguments(self, parser):
        parser.add_argument("--root", type=Path, help="Repository root; defaults to the Django BASE_DIR.")
        parser.add_argument("--dry-run", action="store_true", help="Validate and roll back all database writes.")
        parser.add_argument("--format", choices=("text", "json"), default="text")

    def handle(self, *args, **options):
        try:
            counts = bootstrap_repository(root=options["root"], dry_run=options["dry_run"])
        except BootstrapDataError as exc:
            raise CommandError(str(exc)) from exc

        payload = {"status": "validated" if options["dry_run"] else "imported", "counts": counts}
        if options["format"] == "json":
            self.stdout.write(json.dumps(payload, sort_keys=True))
            return
        self.stdout.write(self.style.SUCCESS(f"Bootstrap {payload['status']}."))
        for name, count in counts.items():
            self.stdout.write(f"  {name}: {count}")
