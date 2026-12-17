"""A hospital's usage for one calendar month, derived from the source tables
(Phase 23, design A1). Never stored until an invoice is issued (then frozen
onto it): one source of truth, the rows themselves.

Counters (the keys a plan prices and limits):

- ``active_pregnancies`` -- her pregnancies at the hospital that were open at
  any moment of the month: begun before its end, and still active or ended
  (discharged or an outcome date) on or after its first day;
- ``readings`` -- readings the platform *received* in the month (by
  ``created_at``; a backdated reading counts when it arrived), with the split by
  source (manual, band, verified lab report) shown beside it;
- ``ai_calls`` -- calls to the AI provider attributed to the hospital (each
  attempt is billed, so retries count), with the provider's **reported** cost
  in US dollars (null when it reported none; never estimated) and how many
  calls had no cost reported. The cost is information, never priced: it is in
  another currency and not ours to mark up silently;
- ``emails`` -- emails the outbox *sent* for the hospital (alert, family and
  reminder emails);
- ``storage_mb`` -- the hospital's stored files now (not deleted, bytes still
  held), in megabytes: a snapshot when counted, not a monthly average;
- ``staff_seats`` -- active staff accounts now (a snapshot).

Every figure is one aggregate query over the given hospitals (grouped by
hospital), so a page of 20 hospitals and a page of 2 cost the same number of
queries. Callers outside a tenant (the console) run under the bypass and pass
the hospitals explicitly; every query names them.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from django.apps import apps
from django.db.models import Count, Q, Sum

METRICS: dict[str, tuple[str, str]] = {
    "active_pregnancies": ("Active pregnancies", "pregnancies"),
    "readings": ("Readings received", "readings"),
    "ai_calls": ("AI calls", "calls"),
    "emails": ("Emails sent", "emails"),
    "storage_mb": ("Stored files", "MB"),
    "staff_seats": ("Active staff accounts", "accounts"),
}
SNAPSHOT_METRICS = ("storage_mb", "staff_seats")
READING_SOURCES = ("manual", "device", "lab_report")


class MonthError(ValueError):
    pass


@dataclass(frozen=True)
class Month:
    first_day: date
    last_day: date

    @property
    def label(self) -> str:
        return self.first_day.strftime("%Y-%m")

    @property
    def since(self) -> datetime:
        return datetime.combine(self.first_day, datetime.min.time(), tzinfo=UTC)

    @property
    def until(self) -> datetime:
        return datetime.combine(self.last_day + timedelta(days=1), datetime.min.time(), tzinfo=UTC)

    def has_ended(self, today: date) -> bool:
        return today > self.last_day

    @classmethod
    def of(cls, day: date) -> Month:
        first = day.replace(day=1)
        following = (first + timedelta(days=32)).replace(day=1)
        return cls(first, following - timedelta(days=1))

    @classmethod
    def parse(cls, value: str | None, *, today: date) -> Month:
        """``YYYY-MM``; blank = this month. A month that has not begun is refused.
        Months are UTC calendar months (the platform spans time zones; one fixed
        boundary keeps an invoice the same whoever reads it)."""
        if not value:
            return cls.of(today)
        try:
            year, month = (int(part) for part in str(value).strip().split("-"))
            first = date(year, month, 1)
        except ValueError, TypeError:
            raise MonthError("Use a month as YYYY-MM.") from None
        if first > today:
            raise MonthError("That month has not begun.")
        if first.year < 2020:
            raise MonthError("That month is before the platform existed.")
        return cls.of(first)


def empty_usage() -> dict:
    return {
        "active_pregnancies": 0,
        "readings": 0,
        "readings_by_source": dict.fromkeys(READING_SOURCES, 0),
        "ai_calls": 0,
        "ai_cost_usd": None,
        "ai_calls_without_cost": 0,
        "emails": 0,
        "storage_mb": 0.0,
        "staff_seats": 0,
    }


def _active_in(month: Month) -> Q:
    return Q(status="active") | Q(discharged_at__gte=month.since) | Q(outcome_date__gte=month.first_day)


def _credit_transferred_months(result: dict, ids: list, month: Month) -> None:
    """Review batch 40: a transfer moves her pregnancy (``patient``) and her
    readings (``organization_id``, rewritten by the database) to the receiver,
    so every month not yet invoiced was billed to a hospital that never had
    her, and the sender lost the weeks it cared for her. Each reading belongs
    to the hospital that held her when it was taken, and her pregnancy counts
    at each hospital that held her during the month. Fixed query count: the
    transfers decided since the month began, then her pregnancies and readings."""
    transfer = apps.get_model("transfers", "PatientTransfer")
    touching = transfer.objects.filter(
        Q(from_organization_id__in=ids) | Q(to_organization_id__in=ids),
        status="completed",
        decided_at__gte=month.since,
    ).values("patient_id")
    moves: dict = {}
    for patient_id, decided_at, sender in (
        transfer.objects.filter(patient_id__in=touching, status="completed", decided_at__gte=month.since)
        .order_by("decided_at")
        .values_list("patient_id", "decided_at", "from_organization_id")
    ):
        moves.setdefault(patient_id, []).append((decided_at, sender))
    if not moves:
        return

    def held_at(patient_id, moment, now_at):
        """The hospital holding her at ``moment``: the sender of the first
        transfer decided after it, else where she is now."""
        return next((sender for decided_at, sender in moves[patient_id] if decided_at > moment), now_at)

    reading = apps.get_model("monitoring", "VitalReading")
    for patient_id, created_at, source, tagged in reading.objects.filter(
        pregnancy__patient_id__in=list(moves), created_at__gte=month.since, created_at__lt=month.until
    ).values_list("pregnancy__patient_id", "created_at", "source", "organization_id"):
        owner = held_at(patient_id, created_at, tagged)
        if owner == tagged:
            continue
        for org, step in ((tagged, -1), (owner, 1)):
            if org in result:
                usage = result[org]
                usage["readings"] += step
                usage["readings_by_source"][source] = usage["readings_by_source"].get(source, 0) + step

    pregnancy = apps.get_model("patients", "Pregnancy")
    for patient_id, now_at in (
        pregnancy.objects.filter(patient_id__in=list(moves), created_at__lt=month.until)
        .filter(_active_in(month))
        .values_list("patient_id", "patient__organization_id")
    ):
        # The base count put her at her hospital now; she counts instead at
        # every hospital that held her at some point in the month.
        # A sender held her from the transfer before its own (or always) up to
        # its own: inside the month only if that earlier one came before the
        # month ended (review batch 50: B was billed for January when she went
        # A->B in February and B->C in March).
        holders = set()
        previous = None
        for decided_at, sender in moves[patient_id]:
            if previous is not None and previous >= month.until:
                break
            if decided_at >= month.since:
                holders.add(sender)
            previous = decided_at
        if moves[patient_id][-1][0] < month.until:
            holders.add(now_at)
        if now_at in result:
            result[now_at]["active_pregnancies"] -= 1
        for org in holders:
            if org in result:
                result[org]["active_pregnancies"] += 1


def usage_for(organization_ids, month: Month) -> dict[uuid.UUID, dict]:
    """{organization id: usage} for every hospital given (zeros when none)."""
    ids = list(organization_ids)
    result = {pk: empty_usage() for pk in ids}
    if not ids:
        return result

    pregnancy = apps.get_model("patients", "Pregnancy")
    for prow in (
        pregnancy.objects.filter(patient__organization_id__in=ids, created_at__lt=month.until)
        .filter(_active_in(month))
        .values("patient__organization_id")
        .annotate(n=Count("pk"))
        .order_by()
    ):
        result[prow["patient__organization_id"]]["active_pregnancies"] = prow["n"]

    reading = apps.get_model("monitoring", "VitalReading")
    for rrow in (
        reading.objects.filter(organization_id__in=ids, created_at__gte=month.since, created_at__lt=month.until)
        .values("organization_id", "source")
        .annotate(n=Count("pk"))
        .order_by()
    ):
        usage = result[rrow["organization_id"]]
        usage["readings"] += rrow["n"]
        usage["readings_by_source"][rrow["source"]] = usage["readings_by_source"].get(rrow["source"], 0) + rrow["n"]

    _credit_transferred_months(result, ids, month)

    event = apps.get_model("ai", "AIUsageEvent")
    for erow in (
        event.objects.filter(organization_id__in=ids, created_at__gte=month.since, created_at__lt=month.until)
        .values("organization_id")
        .annotate(calls=Count("pk"), reported=Sum("cost"), without_cost=Count("pk", filter=Q(cost__isnull=True)))
        .order_by()
    ):
        usage = result[erow["organization_id"]]
        usage["ai_calls"] = erow["calls"]
        usage["ai_cost_usd"] = str(erow["reported"]) if erow["reported"] is not None else None
        usage["ai_calls_without_cost"] = erow["without_cost"]

    outbox = apps.get_model("notifications", "EmailOutbox")
    for orow in (
        outbox.objects.filter(
            organization_id__in=ids, status="sent", created_at__gte=month.since, created_at__lt=month.until
        )
        .values("organization_id")
        .annotate(n=Count("pk"))
        .order_by()
    ):
        result[orow["organization_id"]]["emails"] = orow["n"]

    asset = apps.get_model("media", "MediaAsset")
    for arow in (
        asset.objects.filter(organization_id__in=ids, is_deleted=False, blob_removed_at__isnull=True)
        .values("organization_id")
        .annotate(total=Sum("size_bytes"))
        .order_by()
    ):
        result[arow["organization_id"]]["storage_mb"] = round((arow["total"] or 0) / (1024 * 1024), 2)

    staff = apps.get_model("staff", "Staff")
    for srow in (
        staff.objects.filter(user__organization_id__in=ids, is_active=True)
        .values("user__organization_id")
        .annotate(n=Count("pk"))
        .order_by()
    ):
        result[srow["user__organization_id"]]["staff_seats"] = srow["n"]
    return result


def against_plan(usage: dict, plan) -> list[dict]:
    """Each counter beside the plan's soft limit: shown, never enforced (X14)."""
    included = (plan.included or {}) if plan is not None else {}
    rows = []
    for key, (label, unit) in METRICS.items():
        used = usage.get(key) or 0
        limit = included.get(key)
        rows.append(
            {
                "metric": key,
                "label": label,
                "unit": unit,
                "used": used,
                "included": limit,
                "over_limit": limit is not None and Decimal(str(used)) > Decimal(str(limit)),
                "snapshot": key in SNAPSHOT_METRICS,
            }
        )
    return rows
