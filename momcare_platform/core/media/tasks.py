"""Celery tasks for documents (Phase 6).

``ocr.run_extraction`` is routed to the ``ocr`` queue (``CELERY_TASK_ROUTES``),
which only the OCR worker consumes: that process has easyocr/torch installed
and keeps one warm Reader. It loads the job by id under ``bypass_rls()`` (a
worker has no request, so no tenant), like every other worker task.

``media.cleanup`` runs hourly from beat on the default queue (and as the
``cleanup_media`` command for a cron).
"""

from __future__ import annotations

from celery import shared_task

from momcare_platform.core.common.rls import bypass_rls


@shared_task(
    name="ocr.run_extraction",
    # A page takes seconds; a 10-page PDF on a cold worker can take a couple of minutes.
    soft_time_limit=4 * 60,
    time_limit=5 * 60,
)
def run_extraction_task(extraction_id: str) -> None:
    from momcare_platform.core.media.models import DocumentExtraction  # noqa: PLC0415
    from momcare_platform.core.media.services import run_extraction  # noqa: PLC0415

    with bypass_rls():
        extraction = DocumentExtraction.objects.select_related("asset").filter(pk=extraction_id).first()
        if extraction is not None:
            run_extraction(extraction)


@shared_task(name="ocr.heartbeat")
def ocr_heartbeat_task() -> None:
    """Phase 9: routed to the ``ocr`` queue (``ocr.*``) by its name, so only the
    OCR worker runs it -- its timestamp is what the console's system health
    shows as the OCR worker's last sign of life."""
    from momcare_platform.core.common import heartbeat  # noqa: PLC0415

    heartbeat.beat(heartbeat.OCR_WORKER)


@shared_task(name="media.expire_stuck_extractions")
def expire_stuck_extractions_task() -> int:
    """Every few minutes from beat: readings killed at the time limit, or never
    picked up, end as failed instead of "processing" for ever."""
    from momcare_platform.core.media.services import expire_stuck_extractions  # noqa: PLC0415

    with bypass_rls():
        return expire_stuck_extractions()


@shared_task(name="media.cleanup")
def cleanup_media_task() -> dict:
    from momcare_platform.core.media.services import cleanup  # noqa: PLC0415

    with bypass_rls():
        return cleanup()
