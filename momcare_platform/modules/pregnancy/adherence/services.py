"""Medicine schedules, doses, the missed-days flag and exercise logs.

Doses are generated from the schedule when first needed and are idempotent
(``bulk_create(ignore_conflicts=True)`` against the one-dose-per-slot unique
constraint), so the screen, the staff timeline and the sweep can all ask for
the same day without double rows.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.notifications import recipients
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.adherence.models import (
    ExerciseLog,
    MedicationDose,
    MedicationMissedFlag,
    MedicationSchedule,
)
from momcare_platform.modules.pregnancy.shared import local_today

logger = logging.getLogger(__name__)

# MC-028: "3 missed days in a row". A day is missed when at least one dose
# scheduled on it was not confirmed as taken (skipped, or never confirmed):
# for the iron/folic-acid style daily medicines this platform schedules, any
# untaken dose is non-adherence, and a clinician can read the detail on the
# timeline. Builder's call, recorded in the Phase 8 design doc.
MISSED_DAYS_IN_A_ROW = 3
# She may confirm a dose for today or yesterday (a late "yes, I took it last
# night"), never a future one and never last week.
CONFIRM_WINDOW_DAYS = 1
# The longest timeline one request may ask for.
MAX_RANGE_DAYS = 92


class AdherenceError(Exception):
    pass


# ── Schedules ────────────────────────────────────────────────────────────────


@transaction.atomic
def save_schedule(medication, *, times: list[str], start_date: date, end_date: date | None, by) -> MedicationSchedule:
    """Create or replace a medicine's schedule. Unconfirmed doses from today on
    whose time is no longer scheduled are removed -- they are placeholders, not
    records -- while every confirmed dose stays."""
    pregnancy = medication.care_plan.pregnancy
    times = sorted(set(times))
    schedule = MedicationSchedule.objects.select_for_update().filter(medication=medication).first()
    if schedule is None:
        schedule = MedicationSchedule.objects.create(
            organization_id=pregnancy.patient.organization_id,
            pregnancy=pregnancy,
            medication=medication,
            times=times,
            start_date=start_date,
            end_date=end_date,
            created_by=by,
            updated_by=by,
        )
        return schedule
    schedule.times = times
    schedule.start_date = start_date
    schedule.end_date = end_date
    schedule.updated_by = by
    schedule.is_active = True
    schedule.deactivated_at = None
    schedule.deactivated_by = None
    schedule.deactivation_reason = ""
    schedule.save()
    _drop_unscheduled_placeholders(schedule, local_today(pregnancy))
    return schedule


def _drop_unscheduled_placeholders(schedule: MedicationSchedule, today: date) -> None:
    pending = schedule.doses.filter(status=MedicationDose.STATUS_PENDING, scheduled_date__gte=today)
    stale = [d.pk for d in pending if not schedule.runs_on(d.scheduled_date) or d.slot not in schedule.times]
    if stale:
        MedicationDose.objects.filter(pk__in=stale).delete()


@transaction.atomic
def stop_schedule(schedule: MedicationSchedule, *, by, reason: str = "") -> None:
    schedule.deactivate(by=by, reason=reason)
    _drop_unscheduled_placeholders(schedule, local_today(schedule.pregnancy))
    clear_flag_if_nothing_to_take(schedule.pregnancy)


def clear_flag_if_nothing_to_take(pregnancy) -> bool:
    """Close her open missed-medicines flag once no medicine is left that she
    could confirm (stopped, or ended before yesterday). Review batch 60: only a
    taken dose cleared it, and a stopped or finished medicine has none to take,
    so she stayed on the worklist and in the KPI until discharge."""
    oldest_confirmable = local_today(pregnancy) - timedelta(days=CONFIRM_WINDOW_DAYS)
    running = MedicationSchedule.objects.filter(pregnancy=pregnancy, is_active=True).filter(
        Q(end_date__isnull=True) | Q(end_date__gte=oldest_confirmable)
    )
    if running.exists():
        return False
    return bool(
        MedicationMissedFlag.objects.filter(pregnancy=pregnancy, cleared_at__isnull=True).update(
            cleared_at=timezone.now()
        )
    )


# ── Doses ────────────────────────────────────────────────────────────────────


def _days(start: date, end: date):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def ensure_doses(pregnancy, start: date, end: date) -> None:
    """Create the dose rows for every active schedule on every day in range,
    never past her today: a future day has nothing to confirm yet, and a
    timeline asked for years ahead must not store years of placeholders."""
    end = min(end, local_today(pregnancy))
    rows = []
    schedules = MedicationSchedule.objects.filter(pregnancy=pregnancy, is_active=True, start_date__lte=end)
    for schedule in schedules:
        if schedule.end_date is not None and schedule.end_date < start:
            continue
        for day in _days(max(start, schedule.start_date), min(end, schedule.end_date or end)):
            rows += [
                MedicationDose(
                    organization_id=schedule.organization_id,
                    schedule=schedule,
                    pregnancy_id=pregnancy.pk,
                    scheduled_date=day,
                    slot=slot,
                )
                for slot in schedule.times
            ]
    if rows:
        MedicationDose.objects.bulk_create(rows, ignore_conflicts=True)


def doses_for(pregnancy, start: date, end: date):
    ensure_doses(pregnancy, start, end)
    return (
        MedicationDose.objects.filter(pregnancy=pregnancy, scheduled_date__gte=start, scheduled_date__lte=end)
        .select_related("schedule__medication")
        .order_by("scheduled_date", "slot", "schedule__created_at")
    )


def dose_state(dose: MedicationDose, today: date) -> str:
    """taken / skipped / missed (never confirmed, day over) / pending."""
    if dose.status == MedicationDose.STATUS_PENDING and dose.scheduled_date < today:
        return "missed"
    return dose.status


@transaction.atomic
def confirm_dose(dose: MedicationDose, *, status: str, by) -> MedicationDose:
    today = local_today(dose.pregnancy)
    if dose.scheduled_date > today:
        raise AdherenceError("This dose is not due yet.")
    if dose.scheduled_date < today - timedelta(days=CONFIRM_WINDOW_DAYS):
        raise AdherenceError("Doses can be confirmed only for today or yesterday.")
    if not dose.schedule.is_active:
        raise AdherenceError("This medicine has been stopped by your care team.")
    dose.status = status
    dose.confirmed_at = timezone.now()
    dose.confirmed_by = by
    dose.save(update_fields=["status", "confirmed_at", "confirmed_by"])
    if status == MedicationDose.STATUS_TAKEN:
        MedicationMissedFlag.objects.filter(pregnancy_id=dose.pregnancy_id, cleared_at__isnull=True).update(
            cleared_at=timezone.now()
        )
    return dose


def day_summary(doses: list[MedicationDose], today: date) -> str:
    """One colour per day for the compliance timeline: taken (green) when every
    dose was taken, missed (red) when the day is over and one was not,
    partial/pending while today is still running, none without doses."""
    if not doses:
        return "none"
    states = [dose_state(d, today) for d in doses]
    if all(s == MedicationDose.STATUS_TAKEN for s in states):
        return "taken"
    if any(s in ("missed", MedicationDose.STATUS_SKIPPED) for s in states) and doses[0].scheduled_date < today:
        return "missed"
    return "pending"


def compliance_timeline(pregnancy, start: date, end: date) -> dict:
    today = local_today(pregnancy)
    by_day: dict[date, list[MedicationDose]] = {}
    for dose in doses_for(pregnancy, start, end):
        by_day.setdefault(dose.scheduled_date, []).append(dose)
    days = []
    counts = {"taken": 0, "skipped": 0, "missed": 0, "pending": 0}
    for day in _days(start, end):
        doses = by_day.get(day, [])
        for d in doses:
            counts[dose_state(d, today)] += 1
        days.append(
            {
                "date": day,
                "summary": day_summary(doses, today),
                "doses": [
                    {
                        "id": str(d.pk),
                        "medication_id": str(d.schedule.medication_id),
                        "medication": d.schedule.medication.text,
                        "slot": d.slot,
                        "status": dose_state(d, today),
                        "confirmed_at": d.confirmed_at,
                    }
                    for d in doses
                ],
            }
        )
    due = counts["taken"] + counts["skipped"] + counts["missed"]
    flag = MedicationMissedFlag.objects.filter(pregnancy=pregnancy, cleared_at__isnull=True).first()
    return {
        "pregnancy_id": str(pregnancy.pk),
        "from": start,
        "to": end,
        "today": today,
        "counts": counts,
        # Taken out of doses whose time has come and gone (today's pending ones
        # are not yet owed); None when nothing was due -- absent is not 100%.
        "adherence_pct": round(100 * counts["taken"] / due, 1) if due else None,
        "missed_flag": (
            {"first_missed_day": flag.first_missed_day, "raised_at": flag.raised_at} if flag is not None else None
        ),
        "days": days,
    }


# ── The missed-days flag ─────────────────────────────────────────────────────


def _day_missed(doses: list[MedicationDose]) -> bool:
    return bool(doses) and any(d.status != MedicationDose.STATUS_TAKEN for d in doses)


@transaction.atomic
def evaluate_missed(pregnancy, *, today: date | None = None) -> MedicationMissedFlag | None:
    """Open a flag when each of the last three completed days had a dose not
    taken. One flag per streak (a partial unique index holds it); the care team
    and she are told once, when it opens."""
    today = today or local_today(pregnancy)
    start = today - timedelta(days=MISSED_DAYS_IN_A_ROW)
    end = today - timedelta(days=1)
    by_day: dict[date, list[MedicationDose]] = {}
    for dose in doses_for(pregnancy, start, end):
        by_day.setdefault(dose.scheduled_date, []).append(dose)
    if not all(_day_missed(by_day.get(day, [])) for day in _days(start, end)):
        return None
    if MedicationMissedFlag.objects.filter(pregnancy=pregnancy, cleared_at__isnull=True).exists():
        return None
    # A taken dose cleared the last flag: those missed days are that streak's,
    # never a new one. A new streak starts after the day it was cleared --
    # without this the next hourly sweep reopened it over the same three days
    # and told everyone again.
    last_cleared = (
        MedicationMissedFlag.objects.filter(pregnancy=pregnancy, cleared_at__isnull=False)
        .order_by("-cleared_at")
        .values_list("cleared_at", flat=True)
        .first()
    )
    if last_cleared is not None:
        cleared_day = timezone.localtime(last_cleared, resolve_location_tz(pregnancy.patient.location)).date()
        if start <= cleared_day:
            return None
    flag = MedicationMissedFlag.objects.create(
        organization_id=pregnancy.patient.organization_id, pregnancy=pregnancy, first_missed_day=start
    )
    patient = pregnancy.patient
    notify(
        recipients.care_team(pregnancy),
        notification_type=Notification.TYPE_MEDICATION_MISSED,
        text=f"{patient.full_name} has not confirmed her medicines for {MISSED_DAYS_IN_A_ROW} days in a row.",
        target_kind=Notification.TARGET_PREGNANCY,
        target_id=pregnancy.pk,
    )
    notify(
        recipients.patient_user(patient),
        notification_type=Notification.TYPE_MEDICATION_REMINDER,
        text=(
            f"You have missed medicines on {MISSED_DAYS_IN_A_ROW} days in a row. Please take them as your care team "
            "advised, or tell them if there is a problem."
        ),
        target_kind=Notification.TARGET_PREGNANCY,
        target_id=pregnancy.pk,
    )
    return flag


def sweep_missed() -> int:
    """Every pregnancy with an active schedule, each in her own zone's day.
    Hourly is enough: a flag needs three whole days. Caller holds the bypass."""
    from momcare_platform.core.patients.models import Pregnancy  # noqa: PLC0415

    opened = 0
    pregnancies = (
        Pregnancy.objects.filter(status=Pregnancy.STATUS_ACTIVE, medication_schedules__is_active=True)
        .distinct()
        .select_related("patient__location__organization")
    )
    for pregnancy in pregnancies:
        try:
            if evaluate_missed(pregnancy) is not None:
                opened += 1
        except Exception:  # noqa: BLE001 - one pregnancy must not stop the sweep
            logger.exception("Medication adherence check failed for pregnancy %s", pregnancy.pk)
    # A flag whose medicines have all stopped or ended has no dose left to clear it.
    flagged = Pregnancy.objects.filter(
        status=Pregnancy.STATUS_ACTIVE, medication_missed_flags__cleared_at__isnull=True
    ).distinct()
    for pregnancy in flagged.select_related("patient__location__organization"):
        try:
            clear_flag_if_nothing_to_take(pregnancy)
        except Exception:  # noqa: BLE001 - one pregnancy must not stop the sweep
            logger.exception("Medication flag check failed for pregnancy %s", pregnancy.pk)
    return opened


def patients_with_missed_medication(queryset):
    """``?care_activity=medication_missed`` and the dashboard count: an open
    missed-days flag on her active pregnancy."""
    from django.db.models import Exists, OuterRef  # noqa: PLC0415

    open_flag = MedicationMissedFlag.objects.filter(
        pregnancy__patient=OuterRef("pk"), pregnancy__status="active", cleared_at__isnull=True
    )
    return queryset.filter(Exists(open_flag))


# ── Exercise ─────────────────────────────────────────────────────────────────


def current_plan(pregnancy):
    """The plan holding the week she is in, else her latest -- the same rule
    as ``current-care-plan``. None after the birth (review batch 47): no plan
    is written postnatally, so the latest antenatal plan's pregnancy exercises
    were listed on her home as today's activities (after a caesarean too)."""
    from momcare_platform.modules.pregnancy.care_plans.models import CareWeek  # noqa: PLC0415

    if pregnancy.birth is not None:
        return None
    today = local_today(pregnancy)
    week = (
        CareWeek.objects.filter(care_plan__pregnancy=pregnancy, week_start__lte=today, week_end__gte=today)
        .select_related("care_plan")
        .first()
    )
    if week is not None:
        return week.care_plan
    return pregnancy.care_plans.order_by("-period_start").first()


def exercise_items(plan) -> list[dict]:
    """The activities of the plan's current exercise section (doctor edits
    applied), each with ``item_key`` and ``text``."""
    from momcare_platform.modules.pregnancy.care_plans.services import layered_section  # noqa: PLC0415

    if plan is None:
        return []
    content = layered_section(plan, "exercise").get("content") or {}
    return [
        {
            "item_key": item.get("item_key"),
            "text": item.get("text", ""),
            "duration_minutes": item.get("duration_minutes"),
            "frequency_per_week": item.get("frequency_per_week"),
        }
        for item in content.get("activities", [])
        if item.get("item_key")
    ]


@transaction.atomic
def log_exercise(pregnancy, plan, *, item_key: str, label: str, day: date, done: bool, by) -> ExerciseLog:
    log, _ = ExerciseLog.objects.update_or_create(
        pregnancy=pregnancy,
        item_key=item_key,
        log_date=day,
        defaults={
            "organization_id": pregnancy.patient.organization_id,
            "care_plan": plan,
            "label": label[:300],
            "done": done,
            "logged_by": by,
        },
    )
    return log
