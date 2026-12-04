"""Celery tasks of the users app."""

from celery import shared_task

from momcare_platform.core.common import retention


@shared_task(name="users.prune_auth_events")
def prune_auth_events_task() -> int:
    """Phase 16: delete sign-in events older than the retention (90 days)."""

    from momcare_platform.core.users.auth_events import prune  # noqa: PLC0415

    return prune(days=retention.effective("auth_events"))
