"""Open a missed-medicines flag where three days in a row had a dose not taken.

Celery beat runs the same check hourly (``adherence.sweep_missed_medication``).
Without a worker, schedule this command hourly instead:

    7 * * * * cd /srv/momcare && uv run python manage.py check_medication_adherence
"""

from django.core.management.base import BaseCommand

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.adherence.services import sweep_missed


class Command(BaseCommand):
    help = "Flag pregnancies whose medicines were missed three days in a row (idempotent)."

    def handle(self, *args, **options):
        with bypass_rls():
            opened = sweep_missed()
        self.stdout.write(f"Opened {opened} missed-medicines flag(s).")
