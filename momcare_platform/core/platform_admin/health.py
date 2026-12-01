"""System health for the console (Phase 9).

A superset of the public ``/health/`` (``core/common/health.py``), reusing its
checks, plus what only the platform team needs and ``/health/`` must not show
to the internet:

- ``database``: up, and the round-trip time of ``SELECT 1``;
- ``redis`` and ``background_jobs``: as ``/health/``;
- ``queues``: messages waiting in each Celery queue (``default``, ``ai``,
  ``email``, ``ocr``) when a broker is configured and answers, else
  ``"not configured"`` / ``"unavailable"``;
- ``worker``, ``escalation``: the heartbeats ``/health/`` reports;
- ``ocr_worker``: the OCR worker's own heartbeat (opt-in, see
  ``MOMCARE_OCR_HEARTBEAT``), else ``"not configured"``;
- ``ai_provider``: configured, and how the last real call went;
- ``recent_failures``: failed emails and failed OCR jobs in the last 24 hours,
  counted from the outbox and extraction tables (rows, not logs);
- ``errors``: ``recent_count`` is null. Application errors are not stored by
  this app (they go to the log and, when ``SENTRY_DSN`` is set, to Sentry), so
  there is nothing honest to count here.
"""

from __future__ import annotations

import time
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.utils import timezone

from momcare_platform.core.common import health as public_health
from momcare_platform.core.common import heartbeat

QUEUES = ("default", "ai", "email", "ocr")
OCR_STALE_AFTER_SECONDS = 3 * 60


def _database() -> dict:
    started = time.perf_counter()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:  # noqa: BLE001 - reported, never raised
        return {"status": "down", "latency_ms": None}
    return {"status": "ok", "latency_ms": round((time.perf_counter() - started) * 1000, 1)}


def _queues(redis_state: str) -> dict | str:
    if not getattr(settings, "REDIS_CONFIGURED", False):
        return "not configured"
    if redis_state != "ok":
        return "unavailable"
    try:
        import redis  # noqa: PLC0415

        client = redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_connect_timeout=1, socket_timeout=1)
        return {name: int(client.llen(name)) for name in QUEUES}
    except Exception:  # noqa: BLE001 - reported, never raised
        return "unavailable"


def _ocr_worker() -> dict:
    if not (getattr(settings, "BACKGROUND_JOBS_ENABLED", False) and getattr(settings, "MOMCARE_OCR_HEARTBEAT", False)):
        return {"state": "not configured", "last_seen_at": None, "age_seconds": None}
    return heartbeat.status(heartbeat.OCR_WORKER, stale_after_seconds=OCR_STALE_AFTER_SECONDS)


def _recent_failures() -> dict:
    from django.apps import apps  # noqa: PLC0415

    since = timezone.now() - timedelta(hours=24)
    outbox = apps.get_model("notifications", "EmailOutbox")
    extraction = apps.get_model("media", "DocumentExtraction")
    return {
        "window_hours": 24,
        "emails_failed": outbox.objects.filter(status=outbox.STATUS_FAILED, created_at__gte=since).count(),
        "ocr_jobs_failed": extraction.objects.filter(status=extraction.STATUS_FAILED, created_at__gte=since).count(),
    }


def system_health() -> dict:
    """Caller must be inside ``bypass_rls()`` (the failure counts read tenant tables)."""
    redis_state = public_health._redis_status()  # noqa: SLF001 - the same check /health/ runs
    database = _database()
    return {
        "status": "ok" if database["status"] == "ok" else "degraded",
        "checked_at": timezone.now(),
        "database": database,
        "redis": redis_state,
        "background_jobs": "queued" if getattr(settings, "BACKGROUND_JOBS_ENABLED", False) else "inline",
        "queues": _queues(redis_state),
        "worker": public_health._worker_status(),  # noqa: SLF001
        "escalation": heartbeat.status(
            heartbeat.ESCALATION, stale_after_seconds=public_health.ESCALATION_STALE_AFTER_SECONDS
        ),
        "ocr_worker": _ocr_worker(),
        "ai_provider": public_health._ai_provider_status(),  # noqa: SLF001
        "recent_failures": _recent_failures(),
        "errors": {
            "recent_count": None,
            "note": "Application errors are not stored by the API; see the logs, and Sentry when SENTRY_DSN is set.",
            "sentry_configured": bool(getattr(settings, "SENTRY_DSN", "")),
        },
    }
