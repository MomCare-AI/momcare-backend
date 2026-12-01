"""Remind patients (in-app + email) and staff (in-app) of appointments in the next 24 hours.

Celery beat runs the same job every 15 minutes (``appointments.send_reminders``).
Without a worker, schedule this command instead, e.g. every 15 minutes:

    */15 * * * * cd /srv/momcare && uv run python manage.py send_appointment_reminders

Idempotent: each appointment is reminded once.
"""

from django.core.management.base import BaseCommand

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.appointments.services import send_appointment_reminders


class Command(BaseCommand):
    help = "Send the 24-hour reminder for every booked appointment not yet reminded."

    def handle(self, *args, **options):
        with bypass_rls():
            sent = send_appointment_reminders()
        self.stdout.write(f"Sent {sent} appointment reminder(s).")
