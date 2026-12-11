"""Who may read a hospital report, over which branches, and for which dates.

A report is hospital governance, not clinical work on one patient, so the
reach is decided here once and every query in ``executive``/``anc``/
``patient_list`` filters on it explicitly (organization *and* branches) --
the worker builds exports under ``bypass_rls()``, where nothing else would.

- ``hospital_admin``: the whole hospital; ``?location=`` narrows to one of its
  branches (another hospital's branch is "not found").
- A **location manager** (any staff account named ``Location.location_manager``
  of an active branch): only the branches they manage; ``?location=`` must be
  one of them (else 404).
- Anyone else on the hospital side: 403.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

from django.conf import settings
from django.utils import timezone

from momcare_platform.core.common.permissions import user_role_code
from momcare_platform.core.locations.models import Location

MAX_REPORT_DAYS = 366
DEFAULT_MONTHS = 6


class ScopeError(Exception):
    """A request the report cannot answer: ``status`` 400, 403 or 404."""

    def __init__(self, message: str, *, status: int, field: str | None = None):
        super().__init__(message)
        self.status = status
        self.field = field

    def body(self) -> dict:
        if self.field:
            return {self.field: [str(self)]}
        return {"detail": str(self)}


@dataclass(frozen=True)
class ReportScope:
    organization_id: uuid.UUID
    # None = every branch of the hospital.
    location_ids: tuple[uuid.UUID, ...] | None

    def narrow(self, queryset, location_path: str):
        """``queryset`` limited to this scope's branches (``location_path`` is
        the ORM path from its model to ``Location``'s id)."""
        if self.location_ids is None:
            return queryset
        return queryset.filter(**{f"{location_path}__in": self.location_ids})

    def as_json(self) -> list[str] | None:
        return None if self.location_ids is None else [str(pk) for pk in self.location_ids]

    @classmethod
    def from_json(cls, organization_id, location_ids) -> ReportScope:
        return cls(
            organization_id=organization_id,
            location_ids=None if location_ids is None else tuple(uuid.UUID(str(pk)) for pk in location_ids),
        )


def is_report_reader(user) -> bool:
    if user_role_code(user) == settings.ROLE_HOSPITAL_ADMIN:
        return True
    return managed_location_ids(user) != ()


def managed_location_ids(user) -> tuple[uuid.UUID, ...]:
    if user.organization_id is None:
        return ()
    return tuple(
        Location.objects.filter(organization_id=user.organization_id, location_manager=user, is_active=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def resolve_scope(user, location_param) -> ReportScope:
    org_id = user.organization_id
    if org_id is None:
        raise ScopeError("Reports are for hospital staff.", status=403)
    requested = None
    if location_param:
        try:
            requested = uuid.UUID(str(location_param))
        except ValueError:
            raise ScopeError("Location not found.", status=404) from None
    if user_role_code(user) == settings.ROLE_HOSPITAL_ADMIN:
        if requested is None:
            return ReportScope(org_id, None)
        if not Location.objects.filter(pk=requested, organization_id=org_id).exists():
            raise ScopeError("Location not found.", status=404)
        return ReportScope(org_id, (requested,))
    managed = managed_location_ids(user)
    if not managed:
        raise ScopeError("Reports are for hospital administrators and location managers.", status=403)
    if requested is None:
        return ReportScope(org_id, managed)
    if requested not in managed:
        raise ScopeError("Location not found.", status=404)
    return ReportScope(org_id, (requested,))


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    since: datetime  # start of ``start``, in ``tz``
    until: datetime  # start of the day after ``end``, in ``tz``
    tz: tzinfo

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


def _day(value, field: str) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        raise ScopeError("Enter a date as YYYY-MM-DD.", status=400, field=field) from None
    if not date(1900, 1, 1) <= day <= date(2100, 12, 31):
        # 9999-12-31 overflowed the day after it (a 500), and no report spans that.
        raise ScopeError("Enter a date between 1900 and 2100.", status=400, field=field)
    return day


def resolve_period(start_value, end_value, *, tz: tzinfo | None = None) -> Period:
    """``from``/``to`` (inclusive local days). Default: the last six calendar
    months, this one included -- what the portal's trend chart shows."""
    tz = tz or timezone.get_current_timezone()
    today = timezone.localtime(timezone.now(), tz).date()
    end = _day(end_value, "to") or today
    start = _day(start_value, "from")
    if start is None:
        month, year = end.month - (DEFAULT_MONTHS - 1), end.year
        while month < 1:
            month += 12
            year -= 1
        start = date(year, month, 1)
    if start > end:
        raise ScopeError("The start date is after the end date.", status=400, field="from")
    if (end - start).days + 1 > MAX_REPORT_DAYS:
        raise ScopeError(f"Choose a period of at most {MAX_REPORT_DAYS} days.", status=400, field="from")
    return Period(
        start=start,
        end=end,
        since=datetime.combine(start, time.min, tzinfo=tz),
        until=datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz),
        tz=tz,
    )
