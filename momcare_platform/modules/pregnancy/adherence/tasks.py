"""The missed-medicines sweep as a Celery task (beat: hourly, default queue).

The ``check_medication_adherence`` management command runs the same function
under the same ``bypass_rls()`` scope for a cron where beat is not running.
Idempotent: one open flag per pregnancy (partial unique index).
"""

from celery import shared_task

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.adherence.services import sweep_missed


@shared_task(name="adherence.sweep_missed_medication")
def sweep_missed_medication_task() -> int:
    # Every hospital's schedules in one pass -- the sanctioned bypass, as for
    # escalation. A worker has no request and no hospital.
    with bypass_rls():
        return sweep_missed()
