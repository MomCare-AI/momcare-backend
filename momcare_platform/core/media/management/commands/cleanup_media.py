"""Remove expired unattached uploads and soft-deleted document bytes past the
grace period (Phase 6). Beat runs the same work hourly (``media.cleanup``);
this command is for a cron or a manual run.

    uv run python manage.py cleanup_media
"""

from django.core.management.base import BaseCommand

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.media.services import cleanup


class Command(BaseCommand):
    help = "Remove expired unattached uploads and soft-deleted document files past the grace period."

    def handle(self, *args, **options):
        with bypass_rls():
            result = cleanup()
        self.stdout.write(f"Expired unattached uploads removed: {result['expired']}")
        self.stdout.write(f"Soft-deleted files purged: {result['purged']}")
