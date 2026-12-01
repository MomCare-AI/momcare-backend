"""Health check endpoint for load balancers and uptime monitors.

Plain Django view (not DRF) so it bypasses the JWT/IsAuthenticated default and
stays dependency-free. Verifies database connectivity so the check reflects
readiness, not just that the process is up.

It also reports, without making any network call, whether the AI provider
worked the last time it was used (``ai_provider``). AI is never a readiness
condition: a failing AI provider leaves the status at 200, because every AI
feature already falls back when the provider is down.
"""

import importlib

from django.conf import settings
from django.db import connection
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET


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

    return JsonResponse({"status": "ok", "database": "ok", "ai_provider": _ai_provider_status()})
