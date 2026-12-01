"""AI summary generation on a worker (the ``ai`` queue).

Queued only through ``core.ai.services.schedule_patient_summary`` (via
``core.common.tasks.enqueue``); with no broker the same summary is written
inline instead.
"""

from celery import shared_task

from momcare_platform.core.ai.services import run_queued_summary


@shared_task(name="ai.generate_summary")
def generate_summary_task(patient_id: str, deactivated: bool = False) -> None:
    run_queued_summary(patient_id, deactivated)
