"""Health check endpoint for load balancers and uptime monitors.

Plain Django view (not DRF) so it bypasses the JWT/IsAuthenticated default and
stays dependency-free. Verifies database connectivity so the check reflects
readiness, not just that the process is up.

It also reports, without making any network call, whether the AI provider
worked the last time it was used (``ai_provider``). AI is never a readiness
condition: a failing AI provider leaves the status at 200, because every AI
feature already falls back when the provider is down.

Phase 2 adds the background-job picture, also never a readiness condition (the
app runs every job inline when Redis is absent or unreachable):

- ``redis``: ``"ok"`` / ``"down"`` / ``"not configured"`` (a 1-second ping);
- ``worker``: the age of the last ``common.heartbeat`` a worker ran (beat sends
  one a minute), or ``"not configured"`` without a broker;
- ``escalation``: the age of the last escalation sweep, from beat *or* the
  ``escalate_alerts`` cron -- the clinical clock, so it is reported either way.
"""

import importlib
import logging

from django.conf import settings
from django.db import connection
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from momcare_platform.core.common import heartbeat

logger = logging.getLogger(__name__)

# Beat sends a heartbeat every minute; three missed in a row is "stale".
WORKER_STALE_AFTER_SECONDS = 3 * 60
# The Railway cron can only run every 5 minutes; beat every minute. Stale once
# two cron intervals have passed without a sweep.
ESCALATION_STALE_AFTER_SECONDS = 10 * 60


def _ai_provider_status() -> dict:
    """Configured or not, plus the outcome of the most recent real call.

    The AI client lives in ``core.ai``; it is imported lazily so this module
    keeps no import-time dependency on it.
    """
    configured = bool(getattr(settings, "OPENROUTER_API_KEY", ""))
    status: dict = {"configured": configured, "last_call": "unknown", "last_call_at": None}
    try:
        client = importlib.import_module("momcare_platform.core.ai.openrouter_client")
        outcome = client.last_call_outcome()
    except Exception:  # noqa: BLE001 - the health check must never fail on this
        outcome = None
    if outcome:
        status["last_call"] = "ok" if outcome.get("ok") else "failed"
        status["last_call_at"] = outcome.get("at")
        if not outcome.get("ok") and outcome.get("status_code"):
            status["last_status_code"] = outcome["status_code"]
    return status


def _redis_status() -> str:
    if not getattr(settings, "REDIS_CONFIGURED", False):
        return "not configured"
    try:
        import redis  # noqa: PLC0415

        client = redis.Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=1)
        client.ping()
    except Exception:  # noqa: BLE001 - reported, never fatal
        logger.warning("health: Redis did not answer a ping")
        return "down"
    return "ok"


def _worker_status() -> dict:
    if not getattr(settings, "BACKGROUND_JOBS_ENABLED", False):
        return {"state": "not configured", "last_seen_at": None, "age_seconds": None}
    return heartbeat.status(heartbeat.WORKER, stale_after_seconds=WORKER_STALE_AFTER_SECONDS)


@never_cache
@require_GET
def health_check(request):
    """Return 200 when the app can reach the database, 503 otherwise."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:  # noqa: BLE001 — any DB failure means not ready
        return JsonResponse({"status": "error", "database": "down"}, status=503)

    return JsonResponse(
        {
            "status": "ok",
            "database": "ok",
            "redis": _redis_status(),
            "worker": _worker_status(),
            "escalation": heartbeat.status(heartbeat.ESCALATION, stale_after_seconds=ESCALATION_STALE_AFTER_SECONDS),
            "background_jobs": "queued" if getattr(settings, "BACKGROUND_JOBS_ENABLED", False) else "inline",
            "ai_provider": _ai_provider_status(),
        },
    )
