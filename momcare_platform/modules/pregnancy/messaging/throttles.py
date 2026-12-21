"""Her message allowance: scopes ``care_messages`` (20 a day, a rolling 24
hours) and ``care_messages_burst`` (5 a minute), per account, counted with the
assistant's own counter (``assistant/throttles.py``). The view counts a message
only once it is about to be stored: a refused, invalid or replayed (same
``client_id``) message does not use up her day."""

from __future__ import annotations

from momcare_platform.modules.pregnancy.assistant import throttles as account_throttles


class CareMessageDayThrottle(account_throttles.AccountRateThrottle):
    scope = "care_messages"


class CareMessageBurstThrottle(account_throttles.AccountRateThrottle):
    scope = "care_messages_burst"


CLASSES = (CareMessageDayThrottle, CareMessageBurstThrottle)


def take(request, view) -> float | None:
    return account_throttles.take(request, view, CLASSES)


def left_today(request, view=None) -> int:
    return account_throttles.questions_left_today(request, view, CareMessageDayThrottle)


def daily_limit() -> int:
    return account_throttles.daily_limit(CareMessageDayThrottle)
