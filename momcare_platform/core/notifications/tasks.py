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


@shared_task(name="push.send")
def send_push_task(notification_id: str) -> dict:
    """22 Dec 2026: push one notification to its recipient's phones (routed to
    the ``email`` queue, ``CELERY_TASK_ROUTES``). Not retried: a push is a
    courtesy beside the in-app row, and a late one is worse than none."""
    from momcare_platform.core.notifications.push import send_notification_push  # noqa: PLC0415

    return send_notification_push(notification_id)


@shared_task(name="common.check_heartbeats")
def check_heartbeats_task() -> dict:
    """Phase 13: email the operator when the escalation clock has stopped
    (``core/notifications/ops.py``)."""
    from momcare_platform.core.notifications.ops import check_heartbeats  # noqa: PLC0415

    return check_heartbeats()


@shared_task(name="notifications.prune")
def prune_notifications_task() -> int:
    """Phase 13: remove notifications read more than the retention ago."""
    from momcare_platform.core.notifications.retention import prune_read_notifications  # noqa: PLC0415

    return prune_read_notifications()
