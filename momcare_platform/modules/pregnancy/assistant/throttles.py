"""Her question allowance: a day's questions (a rolling 24 hours; scope
``assistant`` for the free amount, ``assistant_plus`` with MomCare Plus) and
``assistant_burst`` (5 a minute), per account, rates in
``REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]`` like every other scope.

DRF counts a request when its throttles run, before the view. Here the view
calls ``take()`` itself, after her consent and the length check, so a refused
or invalid request does not use up her day; both limits are checked before
either is counted, so a request refused by one does not use the other.
Counters live in the default cache (``conftest.py`` clears it between tests).

The same counting serves her care messages (``messaging/throttles.py``): pass
its own throttle classes to ``take`` / ``left_today``.
"""

from __future__ import annotations

from datetime import UTC, datetime

from rest_framework.settings import api_settings
from rest_framework.throttling import UserRateThrottle

from momcare_platform.core.billing import plus


class AccountRateThrottle(UserRateThrottle):
    """Per account, rate read from ``DEFAULT_THROTTLE_RATES[scope]`` when used."""

    def get_rate(self):
        # Read now, not at import: the class attribute DRF binds at import time
        # would miss a rate changed in settings (tests, an env override).
        return api_settings.DEFAULT_THROTTLE_RATES[self.scope]


class AssistantDayThrottle(AccountRateThrottle):
    """Her free day. One history whatever her plan (the key is the scope), so
    getting Plus never forgets what she has already asked."""

    scope = "assistant"


class AssistantPlusDayThrottle(AssistantDayThrottle):
    def get_rate(self):
        return api_settings.DEFAULT_THROTTLE_RATES[plus.assistant_scope(plus.PLUS)]


def day_class(plan: str) -> type[AssistantDayThrottle]:
    return AssistantPlusDayThrottle if plan == plus.PLUS else AssistantDayThrottle


class AssistantBurstThrottle(AccountRateThrottle):
    scope = "assistant_burst"


def _recent(throttle: AccountRateThrottle, request, view) -> None:
    throttle.key = throttle.get_cache_key(request, view)
    throttle.history = throttle.cache.get(throttle.key, []) if throttle.key else []
    throttle.now = throttle.timer()
    while throttle.history and throttle.history[-1] <= throttle.now - throttle.duration:
        throttle.history.pop()


def take(request, view, classes=None) -> float | None:
    """Count one question, or return how many seconds to wait (nothing counted)."""
    throttles = [cls() for cls in (classes or (AssistantDayThrottle, AssistantBurstThrottle))]
    waits = []
    for throttle in throttles:
        _recent(throttle, request, view)
        if len(throttle.history) >= throttle.num_requests:
            waits.append(throttle.wait() or 0.0)
    if waits:
        return max(waits)
    for throttle in throttles:
        throttle.throttle_success()
    return None


def questions_left_today(request, view=None, throttle_class=None) -> int:
    throttle = (throttle_class or AssistantDayThrottle)()
    _recent(throttle, request, view)
    return max(0, throttle.num_requests - len(throttle.history))


def daily_limit(throttle_class=None) -> int:
    return (throttle_class or AssistantDayThrottle)().num_requests


def allowance(request, view, plan: str) -> plus.Allowance:
    """Her day of questions on ``plan``."""
    throttle = day_class(plan)()
    _recent(throttle, request, view)
    limit, history = throttle.num_requests, throttle.history
    resets_at = None
    if len(history) >= limit > 0:
        # Newest first: the one whose end frees the next question.
        resets_at = datetime.fromtimestamp(history[limit - 1] + throttle.duration, tz=UTC)
    return plus.Allowance(limit=limit, used=len(history), resets_at=resets_at)


def give_back(request, view, plan: str) -> None:
    """Uncount her newest question: the assistant could not answer it."""
    throttle = day_class(plan)()
    _recent(throttle, request, view)
    if throttle.history:
        throttle.cache.set(throttle.key, throttle.history[1:], throttle.duration)
