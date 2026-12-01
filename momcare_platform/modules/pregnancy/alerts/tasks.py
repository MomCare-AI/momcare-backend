"""The escalation sweep as a Celery task, scheduled every minute by beat
(``CELERY_BEAT_SCHEDULE["escalate-alerts"]``, default queue).

The ``escalate_alerts`` management command (the Railway cron today) and this
task call the same function under the same ``bypass_rls()`` scope and write the
same heartbeat, so there is one behaviour to reason about and /health/ shows the
age of whichever clock is ticking. Running both at once is safe: the tier is
computed from the clock and each alert row is locked with SKIP LOCKED.
"""

from celery import shared_task

from momcare_platform.core.common import heartbeat
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.alerts.services import escalate_due_alerts


@shared_task(name="alerts.escalate_due_alerts")
def escalate_due_alerts_task() -> int:
    """Returns how many alerts moved, so the result shows up in Celery's log."""
    # Every hospital's open alerts in one pass, by design -- the sanctioned
    # bypass, exactly as the management command does it. Without it a worker
    # (no request, no hospital) would see zero alerts under RLS.
    with bypass_rls():
        moved = escalate_due_alerts()
    heartbeat.beat(heartbeat.ESCALATION)
    return moved
