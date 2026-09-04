from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Migrate, import preserved repository data, and run readiness checks."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Validate import without retaining imported rows.")

    def handle(self, *args, **options):
        call_command("migrate", interactive=False)
        call_command("bootstrap_data", dry_run=options["dry_run"])
        if not options["dry_run"]:
            call_command("doctor", require_data=True)
