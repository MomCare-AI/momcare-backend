"""Single home for timezone math.

Storage is UTC everywhere (``USE_TZ=True``). Zone intent is always an IANA name
(never a persisted offset). Display uses the logged-in user's zone; month-based
business rules use the patient's Location zone.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

UTC = ZoneInfo("UTC")


def _as_zoneinfo(tz) -> ZoneInfo:
    return tz if isinstance(tz, ZoneInfo) else ZoneInfo(str(tz))


def resolve_display_tz(user) -> ZoneInfo:
    """Display zone for ``user`` — their timezone, or UTC when absent/anonymous."""
    tz = getattr(user, "timezone", None)
    return _as_zoneinfo(tz) if tz else UTC


def month_start_utc_for_tz(tz, instant: datetime | None = None) -> datetime:
    """Aware UTC instant of 00:00 on the first of ``instant``'s month, seen from ``tz``."""
    tz = _as_zoneinfo(tz)
    instant = instant or timezone.now()
    local = instant.astimezone(tz)
    local_month_start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return local_month_start.astimezone(UTC)


def resolve_location_tz(location) -> ZoneInfo:
    """Effective IANA zone for `location`: its own, else its organization's, else UTC."""
    tz = getattr(location, "timezone", None)
    if not tz:
        org = getattr(location, "organization", None)
        tz = getattr(org, "timezone", None) or UTC
    return _as_zoneinfo(tz)


def location_month_start(location, instant: datetime | None = None) -> date:
    """First day of ``instant``'s month as seen from ``location``'s timezone.

    Falls back to the organization's timezone, then UTC.
    """
    tz = resolve_location_tz(location)
    instant = instant or timezone.now()
    return instant.astimezone(tz).date().replace(day=1)


def day_bounds_utc_for_tz(tz, day: date) -> tuple[datetime, datetime]:
    """(start_utc, end_utc_exclusive) for calendar ``day`` as seen from ``tz``."""
    tz = _as_zoneinfo(tz)
    start_local = datetime(day.year, day.month, day.day, tzinfo=tz)
    return start_local.astimezone(UTC), (start_local + timedelta(days=1)).astimezone(UTC)


def location_zone_expression(location_path: str):
    """``resolve_location_tz`` as SQL, per row: the branch's zone at
    ``location_path`` (e.g. ``"patient__location"``), else its hospital's, else UTC."""
    from django.db.models import CharField, F, Value  # noqa: PLC0415
    from django.db.models.functions import Coalesce, NullIf  # noqa: PLC0415

    return Coalesce(
        NullIf(F(f"{location_path}__timezone"), Value("")),
        NullIf(F(f"{location_path}__organization__timezone"), Value("")),
        Value("UTC"),
        output_field=CharField(),
    )


def local_date_expression(instant, location_path: str):
    """The calendar day of ``instant`` (an expression, e.g. ``F("delivered_at")`` or
    ``Now()``) in the zone of the branch at ``location_path`` -- per row, in SQL."""
    from django.db.models import DateField, DateTimeField, Func  # noqa: PLC0415
    from django.db.models.functions import Cast  # noqa: PLC0415

    local = Func(location_zone_expression(location_path), instant, function="timezone", output_field=DateTimeField())
    return Cast(local, output_field=DateField())


def with_today(pregnancies, today: date | None, location_path: str = "patient__location"):
    """Review batch 59: "today" for each row is HER branch's date (like her
    reminders and ANC schedule pages, ``shared.local_today``), not the caller's
    (staff default to UTC: from 00:00 to 05:00 in Karachi the worklist and her
    record disagreed on every window edge). A given ``today`` (tests, a branch's
    handover) is used as is."""
    from django.db.models import DateField, Value  # noqa: PLC0415
    from django.db.models.functions import Now  # noqa: PLC0415

    if today is not None:
        return pregnancies.annotate(_today=Value(today, output_field=DateField()))
    return pregnancies.annotate(_today=local_date_expression(Now(), location_path))


def days_from_today(days: int):
    """``_today`` (from ``with_today``) plus ``days``, as a date expression."""
    from django.db.models import DateField, ExpressionWrapper, F  # noqa: PLC0415

    return ExpressionWrapper(F("_today") + timedelta(days=days), output_field=DateField())
