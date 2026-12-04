"""The D15 hand-off as a Celery task, scheduled by beat every minute
(``CELERY_BEAT_SCHEDULE["escalate-unaccepted-emergencies"]``). The
``escalate_unaccepted_emergencies`` command runs the same function for a cron
without beat; running both is safe (each case is escalated once)."""

from celery import shared_task

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.emergencies.services import escalate_unaccepted


@shared_task(name="emergencies.escalate_unaccepted")
def escalate_unaccepted_task() -> int:
    # Every hospital's and NGO's cases in one pass: the sanctioned bypass, as
    # for alert escalation.
    with bypass_rls():
        return escalate_unaccepted()


@shared_task(name="emergencies.prune_ambulance_positions")
def prune_ambulance_positions_task() -> int:
    """Phase 22: a finished case's GPS fixes past their retention, first and
    last kept (``CELERY_BEAT_SCHEDULE["prune-ambulance-positions"]``, daily;
    the ``prune_ambulance_positions`` command is the cron twin). Every NGO's
    cases in one pass: only the bypass may delete a fix."""
    from momcare_platform.modules.pregnancy.emergencies.tracking import prune  # noqa: PLC0415

    with bypass_rls():
        return prune()
