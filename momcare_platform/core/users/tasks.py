"""Celery tasks of the users app."""

from celery import shared_task


@shared_task(name="users.prune_auth_events")
def prune_auth_events_task() -> int:
    """Phase 16: delete sign-in events older than the retention (90 days)."""
    from django.conf import settings  # noqa: PLC0415

    from momcare_platform.core.users.auth_events import prune  # noqa: PLC0415

    return prune(days=settings.MOMCARE_AUTH_EVENT_RETENTION_DAYS)
