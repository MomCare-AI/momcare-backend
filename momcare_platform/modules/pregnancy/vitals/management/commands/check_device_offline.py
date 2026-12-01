"""Tell her and her care team when a paired band has sent no data for 4 hours.

Celery beat runs the same check every 15 minutes (``monitoring.check_device_offline``).
Without a worker, schedule this command instead, e.g. every 15 minutes:

    */15 * * * * cd /srv/momcare && uv run python manage.py check_device_offline

Idempotent: one notice per silence; a band whose notice is still open is skipped.
"""

from django.core.management.base import BaseCommand

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.vitals.devices import check_device_offline


class Command(BaseCommand):
    help = "Open a 'no band data' notice for every paired band silent for over 4 hours."

    def handle(self, *args, **options):
        # Every hospital's bands in one pass, by design: the sanctioned bypass
        # (see core/common/rls.py), as escalate_alerts does.
        with bypass_rls():
            opened = check_device_offline()
        self.stdout.write(f"Opened {opened} 'no data' notice(s).")
