"""Recording AI usage (Phase 16, design A3/X11).

Every feature that calls the AI provider wraps the work in one block::

    with ai_usage(AIUsageEvent.FEATURE_SUMMARY, organization_id=patient.organization_id):
        ... openrouter_client.generate(...) ...

``openrouter_client`` reports each HTTP attempt to the block (``note_call``);
when the block ends, the rows are written under the bypass after the
surrounding transaction commits (``on_commit``; immediately outside one).

Why a block and not a keyword on every client call (the master design's first
idea, a Builder's call in the phase doc): one shared helper,
``generate_with_retries``, serves six features and nests (the summary's
shortening pass), and the care plan sends its two sections from worker
threads. A context value follows all of that without threading an argument
through every layer; the care plan passes it to its threads explicitly
(``contextvars.copy_context``). A call made outside any block is still
recorded, as ``unattributed``, and logged -- never silently dropped.

**Never the prompt or the answer**: only the numbers below. The provider's own
cost is stored as reported, null when it reports none (never estimated).
"""

from __future__ import annotations

import contextvars
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation

from django.db import transaction

logger = logging.getLogger(__name__)

RESEARCH_SUFFIX = "_research"


class _Collector:
    def __init__(self, feature: str, organization_id):
        self.feature = feature
        self.organization_id = organization_id
        self.rows: list[dict] = []
        self._lock = threading.Lock()

    def add(self, row: dict) -> None:
        with self._lock:
            self.rows.append(row)

    def take(self) -> list[dict]:
        with self._lock:
            rows, self.rows = self.rows, []
        return rows


_current: contextvars.ContextVar[_Collector | None] = contextvars.ContextVar("ai_usage", default=None)


def _write(rows: list[dict]) -> None:
    if not rows:
        return
    from momcare_platform.core.ai.models import AIUsageEvent  # noqa: PLC0415
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

    try:
        with bypass_rls():
            AIUsageEvent.objects.bulk_create([AIUsageEvent(**row) for row in rows])
    except Exception:  # noqa: BLE001 - bookkeeping must never break the feature
        logger.warning("Could not record %s AI usage row(s)", len(rows), exc_info=True)


def _flush(collector: _Collector) -> None:
    rows = collector.take()
    if not rows:
        return
    try:
        transaction.on_commit(lambda: _write(rows))
    except Exception:  # noqa: BLE001
        logger.warning("Could not schedule the AI usage rows", exc_info=True)


@contextmanager
def ai_usage(feature: str, organization_id=None) -> Iterator[_Collector]:
    """Attribute every AI call made inside the block to ``feature`` and
    ``organization_id`` (None = a platform-side call)."""
    collector = _Collector(feature, organization_id)
    token = _current.set(collector)
    try:
        yield collector
    finally:
        _current.reset(token)
        _flush(collector)


def _as_int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value) if value >= 0 else None


def _as_cost(value) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        cost = Decimal(str(value))
    except InvalidOperation, ValueError:
        return None
    return cost if cost.is_finite() and cost >= 0 else None


def note_call(
    *,
    model: str,
    ok: bool,
    status_code: int | None,
    usage: dict | None,
    latency_ms: int | None,
    web_search: bool = False,
) -> None:
    """Called by ``openrouter_client`` once per HTTP attempt. ``usage`` is the
    provider's ``usage`` object (token counts, cost) or None. Never raises."""
    try:
        collector = _current.get()
        unattributed = collector is None
        if collector is None:
            from momcare_platform.core.ai.models import AIUsageEvent  # noqa: PLC0415

            collector = _Collector(AIUsageEvent.FEATURE_UNATTRIBUTED, None)
            logger.warning("AI call made outside an ai_usage() block (model=%s); recorded as unattributed", model)
        feature = collector.feature
        if web_search:
            from momcare_platform.core.ai.models import AIUsageEvent  # noqa: PLC0415

            researched = feature + RESEARCH_SUFFIX
            if researched in dict(AIUsageEvent.FEATURE_CHOICES):
                feature = researched
        usage = usage if isinstance(usage, dict) else {}
        collector.add(
            {
                "organization_id": collector.organization_id,
                "feature": feature,
                "model": str(model or "")[:200],
                "ok": bool(ok),
                "status_code": status_code if isinstance(status_code, int) and 0 < status_code < 1000 else None,
                "prompt_tokens": _as_int(usage.get("prompt_tokens")),
                "completion_tokens": _as_int(usage.get("completion_tokens")),
                "total_tokens": _as_int(usage.get("total_tokens")),
                "cost": _as_cost(usage.get("cost")),
                "latency_ms": latency_ms if isinstance(latency_ms, int) and latency_ms >= 0 else None,
            }
        )
        if unattributed:
            _flush(collector)
    except Exception:  # noqa: BLE001 - bookkeeping must never break the feature
        logger.warning("Could not note an AI call", exc_info=True)


def bind_context(fn):
    """``fn`` bound to a copy of the caller's context, taken now -- for a
    worker thread, which otherwise starts without the ``ai_usage`` block.
    Call once per thread (a context cannot be entered by two threads)."""
    context = contextvars.copy_context()

    def run(*args, **kwargs):
        return context.run(fn, *args, **kwargs)

    return run
