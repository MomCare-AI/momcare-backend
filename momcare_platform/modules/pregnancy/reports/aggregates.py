"""Postgres aggregate helpers Django does not ship.

Every figure in a report is computed by the database (no Python loop over a
hospital's rows): medians and 90th percentiles with ``percentile_cont``,
durations with ``EXTRACT(EPOCH ...)``, date spans as plain ``date - date``
(an integer number of days in Postgres).
"""

from __future__ import annotations

from django.db.models import Aggregate, DurationField, ExpressionWrapper, F, FloatField, Func, IntegerField
from django.db.models.functions import Coalesce


class Percentile(Aggregate):
    """``percentile_cont(p) WITHIN GROUP (ORDER BY expr)``: the continuous
    percentile (median at 0.5), NULL over no rows."""

    function = "percentile_cont"
    template = "%(function)s(%(percentile)s) WITHIN GROUP (ORDER BY %(expressions)s)"
    output_field = FloatField()

    def __init__(self, expression, percentile: float, **extra):
        if not 0 <= percentile <= 1:
            raise ValueError("percentile must be between 0 and 1")
        super().__init__(expression, percentile=repr(float(percentile)), **extra)


class EpochSeconds(Func):
    """An interval as seconds (float)."""

    template = "EXTRACT(EPOCH FROM %(expressions)s)"
    output_field = FloatField()


class DaysBetween(Func):
    """``later - earlier`` for two dates: whole days, an integer in Postgres."""

    arg_joiner = " - "
    template = "(%(expressions)s)"
    output_field = IntegerField()


def seconds_between(later: str, earlier) -> EpochSeconds:
    earlier_expr = earlier if not isinstance(earlier, str) else F(earlier)
    return EpochSeconds(ExpressionWrapper(F(later) - earlier_expr, output_field=DurationField()))


def alert_clock_start():
    """Where an alert's ladder started: the transfer restart if any (Phase 11),
    else when it was raised -- the clock time-to-acknowledge is measured on."""
    return Coalesce("ladder_started_at", "raised_at")


def minutes(seconds: float | None) -> float | None:
    return None if seconds is None else round(seconds / 60, 1)


def hours(seconds: float | None) -> float | None:
    return None if seconds is None else round(seconds / 3600, 1)


def percent(numerator: int, denominator: int) -> float | None:
    """Absent is not zero: no denominator means no rate, never 0 %."""
    return round(100 * numerator / denominator, 1) if denominator else None
