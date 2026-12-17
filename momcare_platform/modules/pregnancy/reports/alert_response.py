"""Alert response times (``GET /api/reports/alert-response/``, Phase 17, design C8).

Builds on the executive report's alert section (``executive.alert_section``):
the alerts **raised in the period**, at this hospital and branch scope
(exactly ``scope.py``: the hospital administrator, or a location manager over
their branches), grouped by ``group_by``:

- ``clinician`` -- who acknowledged it (``acknowledged_by``); alerts nobody
  acknowledged form one group of their own (``key: null``);
- ``location`` -- her branch; ``level`` -- medium / high; ``source`` --
  vitals / symptom / lab / sos.

Per group: alerts, acknowledged, median and 90th-percentile minutes to
acknowledge (over the acknowledged ones) and to resolve (over the ones a
clinician resolved, ``resolution = handled``; an alert closed by recovery
measures her readings, not a response), resolved by recovery, resolved without
an acknowledgement, still open, the highest tier reached and how many reached
tier 3. Every duration runs from ``escalation_clock_start`` (``ladder_started_at``
or ``raised_at``): a transferred alert counts on the receiver's clock, as the
ladder itself does. A worsened alert's earlier acknowledgement is cleared by
the worsening, so its time runs to the acknowledgement that stands.

Small groups are **not** suppressed: staff names are governance data inside one
hospital, not patient data (design C8). Database aggregates only: one grouped
query, one totals query and one query for the group names, whatever the
hospital's size (tested).
"""

from __future__ import annotations

from django.db.models import Case, Count, FloatField, Max, Q, When
from django.utils import timezone

from momcare_platform.core.locations.models import Location
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.reports.aggregates import (
    Percentile,
    alert_clock_start,
    minutes,
    seconds_between,
)
from momcare_platform.modules.pregnancy.reports.executive import alerts
from momcare_platform.modules.pregnancy.reports.scope import Period, ReportScope

GROUP_FIELDS = {
    "clinician": "acknowledged_by_id",
    "location": "pregnancy__patient__location_id",
    "level": "level",
    "source": "source",
}
DEFAULT_GROUP = "clinician"
_LEVEL_LABELS = {Alert.LEVEL_MEDIUM: "Medium", Alert.LEVEL_HIGH: "High"}


class GroupByError(ValueError):
    pass


def resolve_group_by(value) -> str:
    value = value or DEFAULT_GROUP
    if value not in GROUP_FIELDS:
        raise GroupByError(f"group_by is one of: {', '.join(GROUP_FIELDS)}.")
    return value


def _metrics():
    ack = seconds_between("acknowledged_at", alert_clock_start())
    handled = Q(status=Alert.STATUS_RESOLVED, resolution=Alert.RESOLUTION_HANDLED)
    # percentile_cont ignores NULLs: a CASE that is NULL outside the subset
    # restricts a percentile to it (un-acknowledged alerts carry no
    # acknowledgement time; only clinician-resolved ones a resolve time).
    resolve = Case(
        When(handled, then=seconds_between("resolved_at", alert_clock_start())),
        default=None,
        output_field=FloatField(),
    )
    return {
        "alerts": Count("pk"),
        "acknowledged": Count("pk", filter=Q(acknowledged_at__isnull=False)),
        "ack_median": Percentile(ack, 0.5),
        "ack_p90": Percentile(ack, 0.9),
        "resolved_by_clinician": Count("pk", filter=handled),
        "resolve_median": Percentile(resolve, 0.5),
        "resolve_p90": Percentile(resolve, 0.9),
        "resolved_by_recovery": Count(
            "pk", filter=Q(status=Alert.STATUS_RESOLVED, resolution=Alert.RESOLUTION_RECOVERED)
        ),
        "resolved_without_acknowledgement": Count(
            "pk", filter=Q(status=Alert.STATUS_RESOLVED, acknowledged_at__isnull=True)
        ),
        "still_open": Count("pk", filter=~Q(status=Alert.STATUS_RESOLVED)),
        "highest_tier": Max("tier"),
        "reached_tier_3": Count("pk", filter=Q(tier__gte=3)),
    }


def _row(values: dict) -> dict:
    return {
        "alerts": values["alerts"],
        "acknowledged": values["acknowledged"],
        "time_to_acknowledge": {
            "median_minutes": minutes(values["ack_median"]),
            "p90_minutes": minutes(values["ack_p90"]),
        },
        "resolved_by_clinician": values["resolved_by_clinician"],
        "time_to_resolve": {
            "median_minutes": minutes(values["resolve_median"]),
            "p90_minutes": minutes(values["resolve_p90"]),
        },
        "resolved_by_recovery": values["resolved_by_recovery"],
        "resolved_without_acknowledgement": values["resolved_without_acknowledgement"],
        "still_open": values["still_open"],
        "highest_tier": values["highest_tier"],
        "reached_tier_3": values["reached_tier_3"],
    }


def _labels(group_by: str, keys: list, organization_id) -> dict:
    ids = [key for key in keys if key is not None]
    if group_by == "clinician":
        # This hospital's people only (in the application as by RLS): anyone
        # else is shown as "Staff of another hospital", never named.
        return {
            u.pk: u.get_full_name() or u.email
            for u in User.objects.filter(pk__in=ids, organization_id=organization_id)
        }
    if group_by == "location":
        return dict(Location.objects.filter(pk__in=ids, organization_id=organization_id).values_list("pk", "name"))
    if group_by == "level":
        return _LEVEL_LABELS
    return dict(Alert.SOURCE_CHOICES)


def _label(group_by: str, key, labels: dict) -> str:
    if key is None:
        return "Not acknowledged" if group_by == "clinician" else "Unknown"
    return labels.get(key) or ("Staff of another hospital" if group_by == "clinician" else str(key))


def build_alert_response(scope: ReportScope, period: Period, group_by: str) -> dict:
    raised = alerts(scope).filter(raised_at__gte=period.since, raised_at__lt=period.until)
    field = GROUP_FIELDS[group_by]
    grouped = list(raised.order_by().values(field).annotate(**_metrics()))
    totals = raised.aggregate(**_metrics())
    labels = _labels(group_by, [row[field] for row in grouped], scope.organization_id)
    groups = [
        {"key": None if row[field] is None else str(row[field]), "label": _label(group_by, row[field], labels)}
        | _row(row)
        for row in grouped
    ]
    groups.sort(key=lambda g: (-g["alerts"], g["label"]))
    return {
        "period": {"from": period.start, "to": period.end, "days": period.days, "timezone": str(period.tz)},
        "scope": {"location_ids": scope.as_json()},
        "group_by": group_by,
        "generated_at": timezone.now(),
        "totals": _row(totals),
        "groups": groups,
        "definitions": {
            "cohort": "Alerts raised in the period at this hospital (and branch scope), except "
            "mental-health screening alerts: each one is a woman's self-harm answer, and exact small counts "
            'could point at her (the executive report shows their count, 1-4 as "<5").',
            "clock": "Durations run from when the alert's escalation ladder started (the raise, or the "
            "transfer that handed it to this hospital).",
            "time_to_acknowledge": "Over acknowledged alerts only; a worsening clears an earlier "
            "acknowledgement, so the time runs to the acknowledgement that stands.",
            "time_to_resolve": "Over alerts a clinician resolved (handled); closures by recovery are counted "
            "separately because they measure her readings, not a response.",
            "clinician": "The person who acknowledged the alert; alerts nobody acknowledged are one group.",
        },
        "notes": [
            "Staff names are shown in full: governance data inside one hospital, not patient data.",
            "Escalation timings and recovery rules have not been reviewed by an obstetrician.",
        ],
    }
