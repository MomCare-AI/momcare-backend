"""Small "I ran at" markers that /health/ reads.

Two clocks matter and neither is visible from a web request: whether a Celery
worker is consuming at all, and whether alert escalation is ticking. Each writes
its timestamp here when it runs, and the health check reports the age.

Kept in the default cache, not a table: production's cache is shared by every
process (Redis when configured, else the database), so what a worker or a cron
container writes, ``web`` reads. A cache that was cleared reads as "never",
which is the honest answer until the next tick a minute later.
"""

from __future__ import annotations

from datetime import datetime

from django.core.cache import cache
from django.utils import timezone

WORKER = "worker"
ESCALATION = "escalation"
# Phase 9: the OCR worker consumes only the ``ocr`` queue, so the default
# worker's heartbeat says nothing about it; beat sends it its own.
OCR_WORKER = "ocr_worker"

# Long enough that a stopped clock is reported as stale (with its age) rather
# than vanishing into "never" -- a week of silence is still worth seeing.
_KEEP_SECONDS = 7 * 24 * 60 * 60


def _key(name: str) -> str:
    return f"heartbeat:{name}"


def beat(name: str) -> None:
    """Record that ``name`` ran now. Never raises: a heartbeat must not fail the job it reports on."""
    try:
        cache.set(_key(name), timezone.now().isoformat(), _KEEP_SECONDS)
    except Exception:  # noqa: BLE001
        return


def last_seen(name: str) -> datetime | None:
    try:
        raw = cache.get(_key(name))
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except TypeError, ValueError:
        return None


def status(name: str, *, stale_after_seconds: int) -> dict:
    """``{"state": "ok"|"stale"|"never", "last_seen_at", "age_seconds"}``."""
    seen = last_seen(name)
    if seen is None:
        return {"state": "never", "last_seen_at": None, "age_seconds": None}
    age = int((timezone.now() - seen).total_seconds())
    return {
        "state": "ok" if age <= stale_after_seconds else "stale",
        "last_seen_at": seen.isoformat(),
        "age_seconds": age,
    }
