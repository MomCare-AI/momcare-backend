"""Care plan jobs on a worker (all routed to the ``ai`` queue).

- ``care_plans.process_assessment``: the plan/advice a new reading calls for,
  queued through ``core.common.tasks.enqueue`` (inline when there is no broker).
- ``care_plans.run_ai_sweeps``: what the ``ai-sweeps`` cron runs today
  (``manage.py run_ai_sweeps``: care plan sweep, then the AI summary refresh),
  scheduled every 15 minutes by beat. The command is called by name so cron and
  beat run exactly the same code.
- ``care_plans.sweep``: the care plan sweep alone (kept for manual use).
"""

import logging

from celery import shared_task
from django.core.cache import cache
from django.core.management import call_command

from momcare_platform.modules.pregnancy.care_plans.services import process_assessment_by_id
from momcare_platform.modules.pregnancy.care_plans.sweep import run_sweep

logger = logging.getLogger(__name__)

# One sweep at a time: a run that overruns its 15 minutes must not have the next
# one start beside it and make the same AI calls twice.
_SWEEP_LOCK = "lock:ai-sweeps"
_SWEEP_SOFT_LIMIT = 14 * 60
_SWEEP_HARD_LIMIT = 15 * 60


@shared_task(name="care_plans.sweep", soft_time_limit=_SWEEP_SOFT_LIMIT, time_limit=_SWEEP_HARD_LIMIT)
def sweep_task() -> dict:
    started, retried = run_sweep()
    return {"started": started, "retried": retried}


@shared_task(name="care_plans.run_ai_sweeps", soft_time_limit=_SWEEP_SOFT_LIMIT, time_limit=_SWEEP_HARD_LIMIT)
def run_ai_sweeps_task() -> None:
    if not cache.add(_SWEEP_LOCK, 1, _SWEEP_HARD_LIMIT):
        logger.info("ai sweeps already running; skipped this tick")
        return
    try:
        call_command("run_ai_sweeps")
    finally:
        cache.delete(_SWEEP_LOCK)


@shared_task(name="care_plans.process_assessment")
def process_assessment_task(assessment_id: str) -> None:
    """Write (or update) the care plan a saved reading calls for -- off the request, so the
    reading saves at once. A failure is logged and left to the sweep to retry."""
    process_assessment_by_id(assessment_id)
