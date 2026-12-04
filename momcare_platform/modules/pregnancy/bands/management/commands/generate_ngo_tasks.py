"""Open NGO coordinator tasks: bands offline for over 4 hours, bands with
repeated low battery, bands due back within 3 days (Phase 10A); supplies at or
below their reorder level and training certificates expiring within 30 days
(Phase 22) -- and close the last two once restocked / renewed.

Beat runs the same function every 15 minutes (``bands.generate_ngo_tasks``).
Without a worker, schedule this command instead:

    */15 * * * * cd /srv/momcare && uv run python manage.py generate_ngo_tasks

Idempotent: a band with an open task of that kind is skipped.
"""

from django.core.management.base import BaseCommand

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.bands.services import generate_tasks


class Command(BaseCommand):
    help = "Open NGO follow-up tasks (offline bands, low battery, returns due, low stock, expiring certificates)."

    def handle(self, *args, **options):
        with bypass_rls():
            created = generate_tasks()
        self.stdout.write("Opened tasks: " + ", ".join(f"{kind} {n}" for kind, n in created.items()))
