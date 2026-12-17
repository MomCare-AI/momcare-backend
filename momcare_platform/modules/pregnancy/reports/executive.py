"""The hospital executive report (``GET /api/reports/executive/``).

Replaces the portal paging through every patient to draw its Reports page.
Each section is a handful of database aggregates over the caller's scope
(``scope.ReportScope``): the number of queries is fixed, whatever the size of
the hospital (``tests/test_executive.py`` counts them).

Every query names the organisation and the branches explicitly, so the report
is the same under a hospital session (RLS from the token) and in the export
worker (``bypass_rls()``).

Transfers (Phase 11): a mother transferred *out* is no longer the sender's --
her pregnancies, readings and alerts moved with her and appear in the
receiver's figures from then on. The sender's report counts her only through
its frozen ``TransferredPatientSnapshot`` (transfers out per month); it never
reads the receiver's live rows.
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db.models import Count, DateTimeField, Exists, ExpressionWrapper, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.fields import DateField
from django.db.models.functions import Coalesce, Greatest, Least, TruncDate, TruncMonth
from django.utils import timezone

from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.core.staff.models import Staff
from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent
from momcare_platform.modules.pregnancy.appointments.models import Appointment
from momcare_platform.modules.pregnancy.delivery import catalogue
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord, Newborn
from momcare_platform.modules.pregnancy.labs.models import LabReview
from momcare_platform.modules.pregnancy.mental_health.models import (
    MentalHealthScreening,
    ScreeningFollowUp,
    positive_screen_q,
)
from momcare_platform.modules.pregnancy.reports.aggregates import (
    DaysBetween,
    Percentile,
    alert_clock_start,
    hours,
    minutes,
    percent,
    seconds_between,
)
from momcare_platform.modules.pregnancy.reports.scope import Period, ReportScope
from momcare_platform.modules.pregnancy.transfers.models import PatientTransfer, TransferredPatientSnapshot
from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit
from momcare_platform.modules.pregnancy.vitals.models import Device, RiskAssessment, VitalReading

LEVELS = (RiskAssessment.LEVEL_LOW, RiskAssessment.LEVEL_MEDIUM, RiskAssessment.LEVEL_HIGH)
CARE_TEAM_ROLES = (settings.ROLE_PROVIDER, settings.ROLE_NURSE, settings.ROLE_CARE_MANAGER)


# ── Scoped base querysets ─────────────────────────────────────────────────────


def patients(scope: ReportScope):
    return scope.narrow(Patient.objects.filter(location__organization_id=scope.organization_id), "location_id")


def pregnancies(scope: ReportScope):
    return scope.narrow(
        Pregnancy.objects.filter(patient__location__organization_id=scope.organization_id), "patient__location_id"
    )


def active_pregnancies(scope: ReportScope):
    return pregnancies(scope).filter(status=Pregnancy.STATUS_ACTIVE, patient__is_active=True)


def alerts(scope: ReportScope):
    """The alerts every report counts exactly. A ``mental_health`` alert is
    raised exactly when a woman's self-harm answer was above 0 (review batch
    46): counted exactly here -- or as part of any total, level, tier or
    clinician group, where a subtraction recovers it -- it undid the "<5" the
    screening section applies. It is counted once, suppressed, in
    ``alert_section``, and in no other figure."""
    return scope.narrow(
        Alert.objects.filter(pregnancy__patient__location__organization_id=scope.organization_id).exclude(
            source=Alert.SOURCE_MENTAL_HEALTH
        ),
        "pregnancy__patient__location_id",
    )


def _mental_health_alerts(scope: ReportScope, period: Period) -> int:
    return scope.narrow(
        Alert.objects.filter(
            pregnancy__patient__location__organization_id=scope.organization_id,
            source=Alert.SOURCE_MENTAL_HEALTH,
            raised_at__gte=period.since,
            raised_at__lt=period.until,
        ),
        "pregnancy__patient__location_id",
    ).count()


def latest_level_subquery():
    """The pregnancy's standing level: the assessment of its latest reading in
    clinical time (``vitals.services.current_risk``), as a subquery."""
    return Subquery(
        RiskAssessment.objects.filter(pregnancy=OuterRef("pk"))
        .order_by(F("reading__recorded_at").desc(nulls_last=True), "-assessed_at")
        .values("final_risk_level")[:1]
    )


# ── Sections ─────────────────────────────────────────────────────────────────


def current_risk_distribution(pregnancy_qs) -> dict:
    rows = dict(
        pregnancy_qs.annotate(level=latest_level_subquery())
        .order_by()
        .values("level")
        .annotate(n=Count("pk"))
        .values_list("level", "n")
    )
    counts = {level: rows.get(level, 0) for level in LEVELS}
    # A pregnancy nobody has measured is not a well one: kept apart from Low.
    counts["not_assessed"] = rows.get(None, 0)
    counts["total"] = sum(rows.values())
    counts["needing_attention"] = counts[RiskAssessment.LEVEL_HIGH] + counts[RiskAssessment.LEVEL_MEDIUM]
    return counts


def risk_section(scope: ReportScope, period: Period) -> dict:
    assessments = scope.narrow(
        RiskAssessment.objects.filter(
            pregnancy__patient__location__organization_id=scope.organization_id,
            reading__recorded_at__gte=period.since,
            reading__recorded_at__lt=period.until,
        ),
        "pregnancy__patient__location_id",
    )
    high, medium = RiskAssessment.LEVEL_HIGH, RiskAssessment.LEVEL_MEDIUM
    totals = assessments.aggregate(
        assessments=Count("pk"),
        low=Count("pk", filter=Q(final_risk_level=RiskAssessment.LEVEL_LOW)),
        medium=Count("pk", filter=Q(final_risk_level=medium)),
        high=Count("pk", filter=Q(final_risk_level=high)),
        level_changes=Count("pk", filter=Q(level_changed=True)),
        flagged_low_confidence=Count("pk", filter=Q(flagged_for_review=True)),
        from_safety_net=Count("pk", filter=Q(final_source__in=["safety_net", "both"])),
        pregnancies=Count("pregnancy", distinct=True),
        peak_high=Count("pregnancy", distinct=True, filter=Q(final_risk_level=high)),
        peak_medium_or_high=Count("pregnancy", distinct=True, filter=Q(final_risk_level__in=[medium, high])),
    )
    return {
        "current": current_risk_distribution(active_pregnancies(scope)),
        "period": {
            "assessments": totals["assessments"],
            "by_final_level": {level: totals[level] for level in LEVELS},
            "level_changes": totals["level_changes"],
            "flagged_low_confidence": totals["flagged_low_confidence"],
            "raised_by_safety_net": totals["from_safety_net"],
            # Each pregnancy once, at the highest level it reached in the period.
            "pregnancies_by_peak_level": {
                RiskAssessment.LEVEL_LOW: totals["pregnancies"] - totals["peak_medium_or_high"],
                RiskAssessment.LEVEL_MEDIUM: totals["peak_medium_or_high"] - totals["peak_high"],
                RiskAssessment.LEVEL_HIGH: totals["peak_high"],
            },
        },
    }


def month_keys(period: Period) -> list[str]:
    keys, year, month = [], period.start.year, period.start.month
    while (year, month) <= (period.end.year, period.end.month):
        keys.append(f"{year:04d}-{month:02d}")
        month += 1
        if month > 12:
            year, month = year + 1, 1
    return keys


def _by_month(queryset, field: str, period: Period) -> dict[str, int]:
    rows = (
        queryset.annotate(month=TruncMonth(field, tzinfo=period.tz))
        .order_by()
        .values("month")
        .annotate(n=Count("pk"))
        .values_list("month", "n")
    )
    return {f"{month:%Y-%m}": n for month, n in rows}


def enrolment_section(scope: ReportScope, period: Period) -> dict:
    in_period = {"created_at__gte": period.since, "created_at__lt": period.until}

    # A transferred-in mother's rows keep the sender's created_at: the receiver
    # counted her as new AND transferred in (review batch 46). A row created
    # before her completed transfer to this hospital is the sender's enrolment.
    def arrived(patient_ref: str):
        return Exists(
            PatientTransfer.objects.filter(
                patient_id=OuterRef(patient_ref),
                to_organization_id=scope.organization_id,
                status=PatientTransfer.STATUS_COMPLETED,
                completed_at__gt=OuterRef("created_at"),
            )
        )

    new_pregnancies = _by_month(
        pregnancies(scope).filter(**in_period).exclude(arrived("patient_id")), "created_at", period
    )
    new_patients = _by_month(patients(scope).filter(**in_period).exclude(arrived("pk")), "created_at", period)
    # The sender's own frozen record of who left (never the receiver's rows).
    transferred_out = _by_month(
        scope.narrow(
            TransferredPatientSnapshot.objects.filter(
                organization_id=scope.organization_id,
                transferred_at__gte=period.since,
                transferred_at__lt=period.until,
            ),
            "from_location_id",
        ),
        "transferred_at",
        period,
    )
    transferred_in = _by_month(
        scope.narrow(
            PatientTransfer.objects.filter(
                to_organization_id=scope.organization_id,
                status=PatientTransfer.STATUS_COMPLETED,
                completed_at__gte=period.since,
                completed_at__lt=period.until,
            ),
            "final_location_id",
        ),
        "completed_at",
        period,
    )
    trend = [
        {
            "month": key,
            "new_pregnancies": new_pregnancies.get(key, 0),
            "new_patients": new_patients.get(key, 0),
            "transferred_in": transferred_in.get(key, 0),
            "transferred_out": transferred_out.get(key, 0),
        }
        for key in month_keys(period)
    ]
    status_rows = dict(
        pregnancies(scope).order_by().values("status").annotate(n=Count("pk")).values_list("status", "n")
    )
    return {
        "trend": trend,
        "totals": {
            "new_pregnancies": sum(new_pregnancies.values()),
            "new_patients": sum(new_patients.values()),
            "transferred_in": sum(transferred_in.values()),
            "transferred_out": sum(transferred_out.values()),
        },
        "active_pregnancies_now": active_pregnancies(scope).count(),
        "pregnancies_by_status": {code: status_rows.get(code, 0) for code, _ in Pregnancy.STATUS_CHOICES},
    }


def alert_section(scope: ReportScope, period: Period) -> dict:
    raised = alerts(scope).filter(raised_at__gte=period.since, raised_at__lt=period.until)
    totals = raised.aggregate(
        total=Count("pk"),
        medium=Count("pk", filter=Q(level=Alert.LEVEL_MEDIUM)),
        high=Count("pk", filter=Q(level=Alert.LEVEL_HIGH)),
        acknowledged=Count("pk", filter=Q(acknowledged_at__isnull=False)),
        resolved=Count("pk", filter=Q(status=Alert.STATUS_RESOLVED)),
        still_open=Count("pk", filter=~Q(status=Alert.STATUS_RESOLVED)),
        reached_tier_2=Count("pk", filter=Q(tier__gte=2)),
        reached_tier_3=Count("pk", filter=Q(tier__gte=3)),
        **{f"source_{code}": Count("pk", filter=Q(source=code)) for code, _ in Alert.SOURCE_CHOICES},
        **{f"resolution_{code}": Count("pk", filter=Q(resolution=code)) for code, _ in Alert.RESOLUTION_CHOICES},
    )
    ack = (
        raised.filter(acknowledged_at__isnull=False)
        .annotate(seconds=seconds_between("acknowledged_at", alert_clock_start()))
        .aggregate(median=Percentile("seconds", 0.5), p90=Percentile("seconds", 0.9))
    )
    escalations = dict(
        scope.narrow(
            AlertEvent.objects.filter(
                alert__pregnancy__patient__location__organization_id=scope.organization_id,
                kind=AlertEvent.KIND_ESCALATED,
                created_at__gte=period.since,
                created_at__lt=period.until,
            ).exclude(alert__source=Alert.SOURCE_MENTAL_HEALTH),
            "alert__pregnancy__patient__location_id",
        )
        .order_by()
        .values("tier")
        .annotate(n=Count("pk"))
        .values_list("tier", "n")
    )
    live = alerts(scope).aggregate(
        open=Count("pk", filter=Q(status=Alert.STATUS_OPEN)),
        acknowledged=Count("pk", filter=Q(status=Alert.STATUS_ACKNOWLEDGED)),
    )
    return {
        "raised": totals["total"],
        "by_level": {Alert.LEVEL_MEDIUM: totals["medium"], Alert.LEVEL_HIGH: totals["high"]},
        # Every figure in this section leaves mental-health alerts out; their
        # count stands alone, 1-4 shown as "<5" like the screening section.
        "by_source": {
            code: (
                _small(_mental_health_alerts(scope, period))
                if code == Alert.SOURCE_MENTAL_HEALTH
                else totals[f"source_{code}"]
            )
            for code, _ in Alert.SOURCE_CHOICES
        },
        "acknowledged": totals["acknowledged"],
        "resolved": totals["resolved"],
        "still_open": totals["still_open"],
        "by_resolution": {code: totals[f"resolution_{code}"] for code, _ in Alert.RESOLUTION_CHOICES},
        "time_to_acknowledge": {
            "alerts": totals["acknowledged"],
            "median_minutes": minutes(ack["median"]),
            "p90_minutes": minutes(ack["p90"]),
        },
        "escalations_by_tier": {str(tier): escalations.get(tier, 0) for tier in (2, 3)},
        "alerts_that_reached_tier": {"2": totals["reached_tier_2"], "3": totals["reached_tier_3"]},
        "live_now": live,
    }


def staff_section(scope: ReportScope, period: Period) -> dict:
    active = active_pregnancies(scope)
    per_role: dict = {}
    for field in ("provider", "nurse", "care_manager"):
        per_role[field] = dict(
            active.filter(**{f"{field}__isnull": False})
            .order_by()
            .values(field)
            .annotate(n=Count("pk"))
            .values_list(field, "n")
        )
    acknowledged = dict(
        alerts(scope)
        .filter(acknowledged_at__gte=period.since, acknowledged_at__lt=period.until, acknowledged_by__isnull=False)
        .order_by()
        .values("acknowledged_by")
        .annotate(n=Count("pk"))
        .values_list("acknowledged_by", "n")
    )
    staff_qs = Staff.objects.filter(
        user__organization_id=scope.organization_id, is_active=True, user__role__code__in=CARE_TEAM_ROLES
    )
    if scope.location_ids is not None:
        on_team = set().union(*(set(ids) for ids in per_role.values()))
        staff_qs = staff_qs.filter(Q(user__locations__in=scope.location_ids) | Q(pk__in=on_team))
    members = list(
        staff_qs.select_related("user", "user__role").distinct().order_by("user__last_name", "user__first_name")
    )
    rows = []
    seen_users = set()
    for member in members:
        seen_users.add(member.user_id)
        role = member.user.role.code if member.user.role is not None else ""
        rows.append(
            {
                "staff_id": str(member.pk),
                "user_id": str(member.user_id),
                "name": member.user.get_full_name(),
                "role": role,
                "active_patients": per_role.get(role, {}).get(member.pk, 0),
                "alerts_acknowledged": acknowledged.get(member.user_id, 0),
            }
        )
    patients_by_role = {role: sum(ids.values()) for role, ids in per_role.items()}
    return {
        "members": rows,
        "active_pregnancies_without": active.aggregate(
            **{
                role: Count("pk", filter=Q(**{f"{role}__isnull": True}))
                for role in ("provider", "nurse", "care_manager")
            }
        ),
        "care_team_assignments": patients_by_role,
        # Acknowledged by someone not on this list (a former member, or the
        # sender's staff before a transfer): counted, never named.
        "alerts_acknowledged_by_others": sum(n for uid, n in acknowledged.items() if uid not in seen_users),
    }


def device_section(scope: ReportScope, period: Period) -> dict:
    """Coverage = days with at least one band reading / patient-days under
    monitoring. A patient-day is a calendar day (in the report's zone) on which
    a pregnancy was open at this hospital: from the later of its enrolment and
    the period start, to the earlier of its outcome, the period end and today."""
    today = timezone.localtime(timezone.now(), period.tz).date()
    last_day = min(period.end, today)
    if last_day < period.start:
        patient_days = 0
    else:
        first = Greatest(TruncDate("created_at", tzinfo=period.tz), Value(period.start, output_field=DateField()))
        # The episode runs to its postnatal DISCHARGE (Phase 18), not to the
        # birth (``outcome_date``): ending it at the birth left the band days
        # after it in the numerator, and coverage read 2000% (review batch 46).
        # An episode ended without a discharge stamp ends at its outcome.
        ended_on = Coalesce(TruncDate("discharged_at", tzinfo=period.tz), "outcome_date")
        last = Least(Coalesce(ended_on, Value(last_day)), Value(last_day, output_field=DateField()))
        patient_days = (
            pregnancies(scope)
            .filter(created_at__lt=period.until)
            .annotate(_ended_on=ended_on)
            # An open episode (no end) stays: excluding on the annotation alone
            # reads NOT (NULL < start) as NULL and dropped every open one.
            .filter(Q(_ended_on__isnull=True) | Q(_ended_on__gte=period.start))
            .aggregate(days=Sum(Greatest(DaysBetween(last, first) + 1, Value(0))))["days"]
            or 0
        )
    readings = scope.narrow(
        VitalReading.objects.filter(
            pregnancy__patient__location__organization_id=scope.organization_id,
            recorded_at__gte=period.since,
            recorded_at__lt=period.until,
        ),
        "pregnancy__patient__location_id",
    ).annotate(day=TruncDate("recorded_at", tzinfo=period.tz))
    band_days = readings.filter(source=VitalReading.SOURCE_DEVICE).values("pregnancy_id", "day").distinct().count()
    any_days = readings.values("pregnancy_id", "day").distinct().count()
    bands_on = scope.narrow(
        Device.objects.filter(
            assigned_pregnancy__patient__location__organization_id=scope.organization_id,
            assigned_pregnancy__status=Pregnancy.STATUS_ACTIVE,
        ),
        "assigned_pregnancy__patient__location_id",
    ).count()
    return {
        "patient_days": patient_days,
        "band_reading_days": band_days,
        "any_reading_days": any_days,
        "band_coverage_percent": percent(band_days, patient_days),
        "any_reading_coverage_percent": percent(any_days, patient_days),
        "active_pregnancies_with_band_now": bands_on,
    }


def lab_section(scope: ReportScope, period: Period) -> dict:
    reviews = scope.narrow(LabReview.objects.filter(organization_id=scope.organization_id), "patient__location_id")
    in_period = {"reviewed_at__gte": period.since, "reviewed_at__lt": period.until}
    totals = reviews.aggregate(
        submitted=Count("pk", filter=Q(created_at__gte=period.since, created_at__lt=period.until)),
        verified=Count("pk", filter=Q(status=LabReview.STATUS_VERIFIED, **in_period)),
        rejected=Count("pk", filter=Q(status=LabReview.STATUS_REJECTED, **in_period)),
        pending_now=Count("pk", filter=Q(status=LabReview.STATUS_PENDING)),
    )
    turnaround = (
        reviews.filter(status=LabReview.STATUS_VERIFIED, **in_period)
        .annotate(seconds=seconds_between("reviewed_at", "created_at"))
        .aggregate(median=Percentile("seconds", 0.5), p90=Percentile("seconds", 0.9))
    )
    return {
        "submitted": totals["submitted"],
        "verified": totals["verified"],
        "rejected": totals["rejected"],
        "pending_now": totals["pending_now"],
        "submit_to_verify": {
            "reviews": totals["verified"],
            "median_hours": hours(turnaround["median"]),
            "p90_hours": hours(turnaround["p90"]),
        },
    }


def appointment_section(scope: ReportScope, period: Period) -> dict:
    """Appointments whose time fell in the period and has passed."""
    until = min(period.until, timezone.now())
    rows = dict(
        scope.narrow(
            Appointment.objects.filter(
                organization_id=scope.organization_id, starts_at__gte=period.since, starts_at__lt=until
            ),
            "location_id",
        )
        .order_by()
        .values("status")
        .annotate(n=Count("pk"))
        .values_list("status", "n")
    )
    by_status = {code: rows.get(code, 0) for code, _ in Appointment.STATUS_CHOICES}
    kept, missed = by_status[Appointment.STATUS_COMPLETED], by_status[Appointment.STATUS_NO_SHOW]
    return {
        "by_status": by_status,
        "kept": kept,
        "no_show": missed,
        # Of the appointments someone marked either way; a past "booked" one
        # nobody marked is reported, never guessed.
        "kept_percent": percent(kept, kept + missed),
        "past_still_unmarked": by_status[Appointment.STATUS_BOOKED],
    }


# ── Phase 18: births, postnatal contacts and screening counts ────────────────

SUPPRESS_BELOW = 5  # mental-health counts of 1-4 are shown as "<5"


def _small(n: int) -> int | str:
    """A mental-health count of 1-4 could point at one woman in a small branch:
    the administrator is not her clinician, so it is shown as "<5"."""
    return "<5" if 0 < n < SUPPRESS_BELOW else n


def birth_section(scope: ReportScope, period: Period) -> dict:
    """Births recorded in the period (design C3), by mode and outcome, and the
    WHO 2022 postnatal contacts within 24 hours and at 48-72 hours. Two
    queries. A contact's denominator is the births old enough to have had it
    (24 h / 72 h before now) -- a birth this morning has not missed anything."""
    now = timezone.now()
    births = scope.narrow(
        BirthRecord.objects.filter(
            organization_id=scope.organization_id, delivered_at__gte=period.since, delivered_at__lt=period.until
        ),
        "pregnancy__patient__location_id",
    )
    pnc = ClinicalVisit.objects.filter(pregnancy=OuterRef("pregnancy"), kind=ClinicalVisit.KIND_PNC)
    within_24h = pnc.filter(visited_at__lt=_hours_after(OuterRef("delivered_at"), 24))
    at_48_72h = pnc.filter(
        visited_at__gte=_hours_after(OuterRef("delivered_at"), 48),
        visited_at__lte=_hours_after(OuterRef("delivered_at"), 72),
    )
    counts = births.annotate(_pnc24=Exists(within_24h), _pnc72=Exists(at_48_72h)).aggregate(
        births=Count("pk"),
        **{f"mode_{code}": Count("pk", filter=Q(mode=code)) for code, _ in catalogue.MODE_CHOICES},
        eligible_24h=Count("pk", filter=Q(delivered_at__lte=now - timedelta(hours=24))),
        pnc_24h=Count("pk", filter=Q(delivered_at__lte=now - timedelta(hours=24), _pnc24=True)),
        eligible_72h=Count("pk", filter=Q(delivered_at__lte=now - timedelta(hours=72))),
        pnc_48_72h=Count("pk", filter=Q(delivered_at__lte=now - timedelta(hours=72), _pnc72=True)),
    )
    babies = Newborn.objects.filter(birth_record__in=births.values("pk")).aggregate(
        babies=Count("pk"),
        **{f"outcome_{code}": Count("pk", filter=Q(outcome=code)) for code, _ in catalogue.OUTCOME_CHOICES},
        weighed=Count("pk", filter=Q(birth_weight_g__isnull=False)),
        low_birth_weight=Count("pk", filter=Q(birth_weight_g__lt=2500)),
    )
    caesarean = sum(counts[f"mode_{code}"] for code in catalogue.CAESAREAN_MODES)
    return {
        "births": counts["births"],
        "by_mode": {code: counts[f"mode_{code}"] for code, _ in catalogue.MODE_CHOICES},
        "caesarean_percent": percent(caesarean, counts["births"]),
        "babies": babies["babies"],
        "by_outcome": {code: babies[f"outcome_{code}"] for code, _ in catalogue.OUTCOME_CHOICES},
        "low_birth_weight": {
            "babies": babies["low_birth_weight"],
            "of_weighed": babies["weighed"],
            "percent": percent(babies["low_birth_weight"], babies["weighed"]),
            "line_g": 2500,
        },
        "pnc_within_24h": {
            "births": counts["pnc_24h"],
            "of": counts["eligible_24h"],
            "percent": percent(counts["pnc_24h"], counts["eligible_24h"]),
        },
        "pnc_48_72h": {
            "births": counts["pnc_48_72h"],
            "of": counts["eligible_72h"],
            "percent": percent(counts["pnc_48_72h"], counts["eligible_72h"]),
        },
        "definition": "Births recorded here in the period; a postnatal contact is a postnatal visit recorded in "
        "its WHO 2022 window (within 24 hours; 48-72 hours) of the recorded birth time. Undercounts contacts not "
        "recorded as postnatal visits.",
    }


def mental_health_section(scope: ReportScope, period: Period) -> dict:
    """Counts only (design C4: the administrator never sees a screening), 1-4
    shown as "<5". One query."""
    screenings = scope.narrow(
        MentalHealthScreening.objects.filter(
            organization_id=scope.organization_id, completed_at__gte=period.since, completed_at__lt=period.until
        ),
        "patient__location_id",
    )
    followed = ScreeningFollowUp.objects.filter(screening=OuterRef("pk"))
    counts = screenings.annotate(_followed=Exists(followed)).aggregate(
        screenings=Count("pk"),
        positive=Count("pk", filter=positive_screen_q()),
        self_harm_answers=Count("pk", filter=Q(self_harm_item_score__gt=0)),
        positive_followed_up=Count("pk", filter=positive_screen_q() & Q(_followed=True)),
    )
    return {key: _small(value) for key, value in counts.items()} | {
        "note": "Counts of 1 to 4 are shown as <5. Screening results are for clinicians; not a diagnosis."
    }


def _hours_after(expression, hours: int):
    return ExpressionWrapper(expression + timedelta(hours=hours), output_field=DateTimeField())


def build_executive(scope: ReportScope, period: Period) -> dict:
    return {
        "period": {"from": period.start, "to": period.end, "days": period.days, "timezone": str(period.tz)},
        "scope": {"location_ids": scope.as_json()},
        "generated_at": timezone.now(),
        "risk": risk_section(scope, period),
        "enrolment": enrolment_section(scope, period),
        "alerts": alert_section(scope, period),
        "staff_workload": staff_section(scope, period),
        "device_coverage": device_section(scope, period),
        "lab_reviews": lab_section(scope, period),
        "appointments": appointment_section(scope, period),
        # Phase 18 (designs C3, C4).
        "births": birth_section(scope, period),
        "mental_health_screening": mental_health_section(scope, period),
        "notes": [
            "Risk levels are the platform's final level (model plus safety net), which an obstetrician has "
            "not reviewed.",
            "Mothers transferred out are counted only in transferred_out; their records belong to the "
            "receiving hospital from the transfer on.",
        ],
    }
