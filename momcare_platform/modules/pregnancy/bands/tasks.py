"""NGO field tasks as a Celery task, scheduled by beat
(``CELERY_BEAT_SCHEDULE["generate-ngo-tasks"]``, default queue). The
``generate_ngo_tasks`` command runs the same function for a cron without beat.
Running both is safe: one open task per band and kind."""

from celery import shared_task

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.bands.services import generate_tasks


@shared_task(name="bands.generate_ngo_tasks")
def generate_ngo_tasks_task() -> dict:
    # Every NGO's bands in one pass: the sanctioned bypass, as for escalation.
    with bypass_rls():
        return generate_tasks()
