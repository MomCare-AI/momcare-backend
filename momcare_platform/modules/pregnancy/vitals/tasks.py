"""The "no band data for 4 hours" check as a Celery task, scheduled by beat
(``CELERY_BEAT_SCHEDULE["check-device-offline"]``, default queue).

The ``check_device_offline`` management command (for a cron where beat is not
running) and this task call the same function under the same ``bypass_rls()``
scope. Running both is safe: a band with an open notice is skipped.
"""

from celery import shared_task

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.vitals.devices import check_device_offline


@shared_task(name="monitoring.check_device_offline")
def check_device_offline_task() -> int:
    # Every hospital's bands in one pass -- the sanctioned bypass, as for
    # escalation. Without it a worker (no request, no hospital) sees no rows.
    with bypass_rls():
        return check_device_offline()
