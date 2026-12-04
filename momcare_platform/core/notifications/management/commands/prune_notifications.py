"""Remove read notifications older than the retention (Phase 13).

    uv run python manage.py prune_notifications [--days 180] [--dry-run]

Only notifications. Append-only and audit tables are never pruned (see
``core/notifications/retention.py``).
"""

from django.core.management.base import BaseCommand

from momcare_platform.core.common import retention
from momcare_platform.core.notifications.retention import prune_read_notifications


class Command(BaseCommand):
    help = "Delete notifications read more than N days ago (MOMCARE_NOTIFICATION_RETENTION_DAYS)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=None)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        days = options["days"] if options["days"] is not None else retention.effective("notifications_read")
        if days < 1:
            self.stderr.write("--days must be at least 1.")
            raise SystemExit(2)
        count = prune_read_notifications(days=days, dry_run=options["dry_run"])
        verb = "would remove" if options["dry_run"] else "removed"
        self.stdout.write(f"{verb} {count} read notification(s) older than {days} days")
