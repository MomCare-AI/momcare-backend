"""Remove a finished emergency's ambulance GPS fixes after the retention,
keeping each case's first and last point (Phase 22, design N4: crew privacy).

    uv run python manage.py prune_ambulance_positions [--days 30] [--dry-run]

Beat runs the same function daily (``emergencies.prune_ambulance_positions``).
Without a worker, schedule this command instead (daily is plenty). Only
``AmbulancePosition`` rows of closed or cancelled cases; nothing else.
"""

from django.core.management.base import BaseCommand

from momcare_platform.core.common import retention
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.emergencies.tracking import prune


class Command(BaseCommand):
    help = "Delete finished cases' ambulance fixes older than N days (first and last kept; default 30)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=None)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        days = options["days"] if options["days"] is not None else retention.effective("ambulance_positions")
        if days < 1:
            self.stderr.write("--days must be at least 1.")
            raise SystemExit(2)
        with bypass_rls():
            count = prune(days=days, dry_run=options["dry_run"])
        verb = "would remove" if options["dry_run"] else "removed"
        self.stdout.write(f"{verb} {count} ambulance position(s) of cases finished over {days} days ago")
