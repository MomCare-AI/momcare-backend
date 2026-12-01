"""The outbox's worker job, on the ``email`` queue (``CELERY_TASK_ROUTES``)."""

from __future__ import annotations

from celery import shared_task


@shared_task(name="email.outbox_send")
def send_outbox_email_task(outbox_id: str) -> None:
    """Send one queued outbox row. Not auto-retried: a failure is written on
    the row (``failed``), where the alert detail shows it, and the next
    escalation of the same alert may try again (only queued/sent rows count
    for the one-per-recipient rule)."""
    from momcare_platform.core.notifications.outbox import deliver  # noqa: PLC0415

    deliver(outbox_id)
