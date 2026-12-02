"""Open NGO coordinator tasks: bands offline for over 4 hours, bands with
repeated low battery, bands due back within 3 days (Phase 10A).

Beat runs the same function every 15 minutes (``bands.generate_ngo_tasks``).
Without a worker, schedule this command instead:

    */15 * * * * cd /srv/momcare && uv run python manage.py generate_ngo_tasks

Idempotent: a band with an open task of that kind is skipped.
"""

from django.core.management.base import BaseCommand

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.bands.services import generate_tasks


class Command(BaseCommand):
    help = "Open NGO field follow-up tasks (offline bands, repeated low battery, returns due)."

    def handle(self, *args, **options):
        with bypass_rls():
            created = generate_tasks()
        self.stdout.write("Opened tasks: " + ", ".join(f"{kind} {n}" for kind, n in created.items()))
