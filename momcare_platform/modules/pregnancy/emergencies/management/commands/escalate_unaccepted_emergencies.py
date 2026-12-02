"""Tell the hospital to arrange transport for every emergency request no NGO
accepted within ``MOMCARE_EMERGENCY_ACCEPT_MINUTES`` (default 10; D15).

Beat runs the same function every minute (``emergencies.escalate_unaccepted``).
Without a worker, schedule this command instead, every minute like
``escalate_alerts``:

    * * * * * cd /srv/momcare && uv run python manage.py escalate_unaccepted_emergencies

Idempotent: each case is escalated once (``transport_escalated_at``). The case
stays open, so an NGO can still accept it afterwards.
"""

from django.core.management.base import BaseCommand

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.emergencies.services import escalate_unaccepted


class Command(BaseCommand):
    help = "Hand unaccepted emergency transport requests back to the hospital (D15)."

    def handle(self, *args, **options):
        with bypass_rls():
            count = escalate_unaccepted()
        self.stdout.write(f"Escalated {count} emergency request(s) to the hospital.")
