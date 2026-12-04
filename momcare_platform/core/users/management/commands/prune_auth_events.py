"""Remove sign-in events older than the retention (Phase 16, design A6).

    uv run python manage.py prune_auth_events [--days 90] [--dry-run]

Only ``AuthEvent`` rows (the security centre's raw events). Sessions, the
platform audit log and every append-only clinical table are never pruned.
"""

from django.core.management.base import BaseCommand

from momcare_platform.core.common import retention
from momcare_platform.core.users.auth_events import prune


class Command(BaseCommand):
    help = "Delete auth events older than N days (default: the retention in force, 90 unless changed in the console)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=None)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        days = options["days"] if options["days"] is not None else retention.effective("auth_events")
        if days < 1:
            self.stderr.write("--days must be at least 1.")
            raise SystemExit(2)
        count = prune(days=days, dry_run=options["dry_run"])
        verb = "would remove" if options["dry_run"] else "removed"
        self.stdout.write(f"{verb} {count} auth event(s) older than {days} days")
