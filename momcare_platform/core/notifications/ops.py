"""Telling the operator when a clock stops (Phase 13).

``/health/`` already reports how old the escalation heartbeat is, but nobody
reads ``/health/`` at 3 a.m. ``check_heartbeats`` (a management command for a
Railway cron, and the beat task ``common.check_heartbeats``) reads the same
heartbeat and, when the escalation sweep has not run for
``MOMCARE_HEARTBEAT_STALE_MINUTES`` (10: two missed 5-minute crons), emails
``MOMCARE_OPS_ALERT_EMAIL`` through the outbox -- at most once per
``MOMCARE_HEARTBEAT_ALERT_COOLDOWN_MINUTES`` (60) while it stays stale.

"Never" (no heartbeat at all, e.g. a cleared cache) is reported too: on a
server that has run before, silence is exactly the failure this watches for.
It does not check itself: if this job stops too, only an external monitor on
``/health/`` notices (DEPLOY.md, "Uptime monitor").
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings

from momcare_platform.core.common import heartbeat

logger = logging.getLogger(__name__)


def check_heartbeats() -> dict:
    """Returns what it found and did: ``{"escalation": {...}, "emailed": bool, "outbox_status": str}``."""
    stale_after = settings.MOMCARE_HEARTBEAT_STALE_MINUTES * 60
    escalation = heartbeat.status(heartbeat.ESCALATION, stale_after_seconds=stale_after)
    result = {"escalation": escalation, "emailed": False, "outbox_status": ""}
    if escalation["state"] == "ok":
        return result
    age = escalation["age_seconds"]
    when = "has never run on this server" if age is None else f"last ran {age // 60} minutes ago"
    logger.error("Alert escalation is not running: it %s", when)
    address = settings.MOMCARE_OPS_ALERT_EMAIL
    if not address:
        return result
    from momcare_platform.core.notifications.outbox import send_ops_email  # noqa: PLC0415

    row = send_ops_email(
        to_email=address,
        subject="MomCare: alert escalation has stopped",
        body=(
            f"The alert escalation sweep {when} (expected every 5 minutes at most).\n\n"
            "Until it runs again, unacknowledged alerts do not climb to the next tier.\n\n"
            "Check, in this order: the escalate-alerts cron service (or the beat and worker services) "
            "in the hosting dashboard; that its DATABASE_URL is set; its last logs. "
            "/health/ shows the heartbeat's age under checks.escalation.\n"
        ),
        kind="escalation_stale",
        cooldown=timedelta(minutes=settings.MOMCARE_HEARTBEAT_ALERT_COOLDOWN_MINUTES),
    )
    result["emailed"] = row.status in ("queued", "sent")
    result["outbox_status"] = row.status
    return result
