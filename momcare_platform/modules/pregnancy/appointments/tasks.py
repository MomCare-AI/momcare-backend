"""Appointment reminders as a Celery task (beat: every 15 minutes).

The ``send_appointment_reminders`` management command runs the same function
under the same ``bypass_rls()`` scope for a cron where beat is not running.
Idempotent: ``reminder_sent_at`` is claimed under a row lock.
"""

from celery import shared_task

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.appointments.services import send_appointment_reminders


@shared_task(name="appointments.send_reminders")
def send_appointment_reminders_task() -> int:
    # Every hospital's appointments in one pass -- the sanctioned bypass.
    with bypass_rls():
        return send_appointment_reminders()
