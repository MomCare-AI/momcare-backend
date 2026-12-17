"""Clinical reminders, derived on read (Phase 17, design C5 / X9).

``state_of`` is the one rule for a reminder's state; ``pregnancies_with_due_reminder``
is the same rule as SQL for the care activities and their dashboard counts
(a test checks both agree). Nothing here writes anything but the clinician's
own ``ClinicalReminderAction`` -- in particular no medicine, prescription,
order or task is ever created by a reminder (a task only when a clinician asks
for one, ``clinical_tasks``).
"""

from __future__ import annotations

from datetime import date, timedelta

from django.db import transaction
from django.db.models import CharField, DateField, DateTimeField, Exists, F, Func, OuterRef, Q, Subquery, Value
from django.db.models.functions import Cast, Coalesce, NullIf
from django.utils import timezone

from momcare_platform.core.common.obstetrics import (
    PREGNANCY_LENGTH_DAYS,
    calculate_gestational_age,
    postnatal_day,
)
from momcare_platform.core.common.ordering import NEWEST_FIRST
from momcare_platform.core.common.people import related_or_none
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.reminders import catalogue
from momcare_platform.modules.pregnancy.reminders.catalogue import ReminderSpec
from momcare_platform.modules.pregnancy.reminders.models import ClinicalReminderAction

# Latest first; the same order in Python and SQL, so both read one "current" row.
LATEST_FIRST = ("-created_at", "-id")


class ReminderError(Exception):
    def __init__(self, message: str, *, code: str, status: int = 400, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field


def _ga_days(pregnancy, today: date) -> int | None:
    if pregnancy.edd is None:
        return None
    return (today - (pregnancy.edd - timedelta(days=PREGNANCY_LENGTH_DAYS))).days


def state_of(
    spec: ReminderSpec,
    pregnancy,
    latest: ClinicalReminderAction | None,
    today: date,
    *,
    delivered_on: date | None = None,
    screened: bool = False,
):
    """(state, reason) of one reminder on ``today``. A recorded action wins
    over the window: only a clinician closes a reminder.

    Phase 18: ``delivered_on`` is the recorded birth's day (None before it).
    An antenatal reminder still open at the birth becomes not applicable. The
    depression screen runs once per phase: ``latest`` is then the latest
    action recorded in the current phase, and ``screened`` says whether a
    screening was completed in it (the act itself marks it done)."""
    if spec.phase == catalogue.PHASE_BOTH and screened:
        return catalogue.DONE, "A screening was completed in this phase."
    if latest is not None:
        if latest.action == catalogue.ACTION_DONE:
            if spec.allows_dose and latest.next_due_on is not None:
                if latest.next_due_on > today:
                    return catalogue.NEXT_DOSE_SCHEDULED, f"Next dose entered for {latest.next_due_on:%d %b %Y}."
                # The next dose's day has come: due again (below).
            else:
                return catalogue.DONE, None
        elif latest.action == catalogue.ACTION_NOT_INDICATED:
            return catalogue.NOT_INDICATED, None
        elif latest.action == catalogue.ACTION_DECLINED:
            return catalogue.DECLINED, None
        elif (
            latest.action == catalogue.ACTION_DEFERRED
            and latest.deferred_until is not None
            and latest.deferred_until > today
        ):
            return catalogue.DEFERRED, f"Deferred until {latest.deferred_until:%d %b %Y}."
    if not pregnancy.is_active:
        return catalogue.NOT_APPLICABLE, "The pregnancy has ended."
    if delivered_on is not None and spec.phase == catalogue.PHASE_ANTENATAL:
        return catalogue.NOT_APPLICABLE, "After the birth (an antenatal reminder)."
    reason = catalogue.not_applicable_reason(spec, pregnancy)
    if reason:
        return catalogue.NOT_APPLICABLE, reason
    if spec.phase == catalogue.PHASE_BOTH and delivered_on is not None:
        day = postnatal_day(delivered_on, today)
        if day is None or day < catalogue.POSTNATAL_SCREEN_FROM_DAY:
            return catalogue.NOT_YET, f"After the birth, due from day {catalogue.POSTNATAL_SCREEN_FROM_DAY}."
        return catalogue.DUE, None
    if spec.window_from_days is None:
        return catalogue.DUE, None
    ga = _ga_days(pregnancy, today)
    if ga is None:
        return catalogue.UNKNOWN, "No EDD: the window cannot be placed."
    if ga < spec.window_from_days:
        return catalogue.NOT_YET, None
    if spec.window_until_days is None or ga <= spec.window_until_days:
        return catalogue.DUE, None
    return spec.after_window, None


# ── The care activities, as SQL ──────────────────────────────────────────────


def _birth_day():
    from momcare_platform.modules.pregnancy.delivery.models import BirthRecord  # noqa: PLC0415

    # Review batch 58: the birth's calendar day in HER branch's zone (else her
    # hospital's, else UTC: ``BirthRecord.delivered_on``), not the caller's. In the
    # request's zone (staff default to UTC) a birth at 02:00 in Karachi was a day
    # earlier, so the care activity listed her as due while her reminder said "not yet".
    location = "pregnancy__patient__location__"
    zone = Coalesce(
        NullIf(F(f"{location}timezone"), Value("")),
        NullIf(F(f"{location}organization__timezone"), Value("")),
        Value("UTC"),
        output_field=CharField(),
    )
    local = Func(zone, F("delivered_at"), function="timezone", output_field=DateTimeField())
    return Subquery(
        BirthRecord.objects.filter(pregnancy=OuterRef("pk"))
        .annotate(day=Cast(local, output_field=DateField()))
        .values("day")[:1],
        output_field=DateField(),
    )


def _open_action_q(prefix: str, today: date) -> Q:
    return Q(**{f"{prefix}_action__isnull": True}) | Q(
        **{f"{prefix}_action": catalogue.ACTION_DEFERRED, f"{prefix}_deferred__lte": today}
    )


def pregnancies_with_due_screen(pregnancies, *, today: date):
    """The depression screen (Phase 18) as SQL: before the birth, no screening
    and no closing action yet; from postnatal day 14, no screening and no
    closing action since the birth."""
    from momcare_platform.modules.pregnancy.delivery.models import BirthRecord  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.mental_health.models import MentalHealthScreening  # noqa: PLC0415

    birth_at = Subquery(BirthRecord.objects.filter(pregnancy=OuterRef("pk")).values("delivered_at")[:1])
    actions = ClinicalReminderAction.objects.filter(pregnancy=OuterRef("pk"), code=catalogue.EPDS_SCREEN)
    since_birth = actions.filter(created_at__gte=OuterRef("_birth_at")).order_by(*LATEST_FIRST)
    latest = actions.order_by(*LATEST_FIRST)
    queryset = pregnancies.filter(status=Pregnancy.STATUS_ACTIVE).annotate(
        _birth_at=birth_at,
        _birth_day=_birth_day(),
        _a_action=Subquery(latest.values("action")[:1]),
        _a_deferred=Subquery(latest.values("deferred_until")[:1]),
        _p_action=Subquery(since_birth.values("action")[:1]),
        _p_deferred=Subquery(since_birth.values("deferred_until")[:1]),
    )
    screenings = MentalHealthScreening.objects.filter(pregnancy=OuterRef("pk"))
    antenatal = Q(_birth_at__isnull=True) & ~Q(Exists(screenings)) & _open_action_q("_a", today)
    postnatal = (
        Q(_birth_day__lte=today - timedelta(days=catalogue.POSTNATAL_SCREEN_FROM_DAY))
        & ~Q(Exists(screenings.filter(completed_at__gte=OuterRef("_birth_at"))))
        & _open_action_q("_p", today)
    )
    return queryset.filter(antenatal | postnatal)


def pregnancies_with_due_reminder(pregnancies, spec: ReminderSpec, *, today: date):
    """Active pregnancies whose ``spec`` reminder is in one of
    ``spec.care_activity_states`` today -- ``state_of`` written as SQL."""
    if spec.phase == catalogue.PHASE_BOTH:
        return pregnancies_with_due_screen(pregnancies, today=today)
    from momcare_platform.modules.pregnancy.delivery.models import BirthRecord  # noqa: PLC0415

    # Phase 18: an antenatal reminder is never due after the recorded birth.
    pregnancies = pregnancies.exclude(Exists(BirthRecord.objects.filter(pregnancy=OuterRef("pk"))))
    latest = ClinicalReminderAction.objects.filter(pregnancy=OuterRef("pk"), code=spec.code).order_by(*LATEST_FIRST)
    queryset = pregnancies.filter(status=Pregnancy.STATUS_ACTIVE).annotate(
        _r_action=Subquery(latest.values("action")[:1]),
        _r_deferred=Subquery(latest.values("deferred_until")[:1]),
        _r_next=Subquery(latest.values("next_due_on")[:1]),
    )
    still_open = Q(_r_action__isnull=True) | Q(_r_action=catalogue.ACTION_DEFERRED, _r_deferred__lte=today)
    if spec.allows_dose:
        still_open |= Q(_r_action=catalogue.ACTION_DONE, _r_next__lte=today)
    queryset = queryset.filter(still_open)
    if spec.code == catalogue.GDM_SCREEN:
        queryset = queryset.exclude(diabetes=Pregnancy.YES)
    if spec.code == catalogue.ASPIRIN_REVIEW:
        all_no = Q()
        for field in catalogue.ASPIRIN_HIGH_RISK_FIELDS:
            all_no &= Q(**{field: Pregnancy.NO})
        queryset = queryset.exclude(all_no)
    if spec.window_from_days is not None:
        # GA(today) >= from  <=>  edd <= today + 280 - from
        queryset = queryset.filter(
            edd__isnull=False, edd__lte=today + timedelta(days=PREGNANCY_LENGTH_DAYS - spec.window_from_days)
        )
        after = spec.after_window in spec.care_activity_states
        if not after and spec.window_until_days is not None:
            # GA(today) <= until  <=>  edd >= today + 280 - until
            queryset = queryset.filter(edd__gte=today + timedelta(days=PREGNANCY_LENGTH_DAYS - spec.window_until_days))
    return queryset


def patients_with_due_reminder(queryset, code: str, today: date | None = None):
    """``?care_activity=gdm_screen_due|aspirin_review_due|td_due|ifa_review_due``
    (+ Phase 18 ``epds_screen_due``) and their dashboard counts (resolved from
    core.patients via importlib)."""
    from django.db.models import Exists  # noqa: PLC0415

    today = today or timezone.localdate()
    spec = catalogue.BY_CODE[code]
    due = pregnancies_with_due_reminder(Pregnancy.objects.filter(patient=OuterRef("pk")), spec, today=today)
    return queryset.filter(Exists(due))


# ── Reading one pregnancy's reminders ────────────────────────────────────────


def _person(user) -> dict | None:
    return None if user is None else {"id": str(user.pk), "name": user.get_full_name() or user.email}


def action_payload(row: ClinicalReminderAction) -> dict:
    return {
        "id": str(row.pk),
        "code": row.code,
        "action": row.action,
        "done_on": row.done_on,
        "deferred_until": row.deferred_until,
        "dose_number": row.dose_number,
        "next_due_on": row.next_due_on,
        "lab_result_id": str(row.lab_result_id) if row.lab_result_id else None,
        "note": row.note,
        "recorded_by": _person(related_or_none(row, "recorded_by")),
        "created_at": row.created_at,
    }


def actions_by_code(pregnancy, organization_id) -> dict[str, list[ClinicalReminderAction]]:
    """Every action on this pregnancy, newest first, by code: one query, plus
    one for the authors -- prefetched, never joined, and only this hospital's
    people (after a transfer the sender's staff are not named to the receiver,
    in the application as by RLS)."""
    from django.db.models import Prefetch  # noqa: PLC0415

    from momcare_platform.core.users.models import User  # noqa: PLC0415

    people = User.objects.filter(organization_id=organization_id).only("id", "first_name", "last_name", "email")
    rows = ClinicalReminderAction.objects.filter(pregnancy=pregnancy).prefetch_related(
        Prefetch("recorded_by", queryset=people)
    )
    grouped: dict[str, list[ClinicalReminderAction]] = {}
    for row in rows.order_by(*LATEST_FIRST):
        grouped.setdefault(row.code, []).append(row)
    return grouped


def _week_label(days: int) -> str:
    return f"{days // 7}+{days % 7}"


def _window(spec: ReminderSpec, pregnancy) -> dict | None:
    if spec.window_from_days is None:
        return None
    start = pregnancy.edd - timedelta(days=PREGNANCY_LENGTH_DAYS) if pregnancy.edd else None
    return {
        "from": _week_label(spec.window_from_days),
        "until": _week_label(spec.window_until_days) if spec.window_until_days is not None else None,
        "from_date": start + timedelta(days=spec.window_from_days) if start else None,
        "until_date": (
            start + timedelta(days=spec.window_until_days) if start and spec.window_until_days is not None else None
        ),
        "after_window": spec.after_window,
    }


def _gdm_context(pregnancy, organization_id) -> dict:
    from momcare_platform.modules.pregnancy.labs.models import LabResult  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.vitals.models import VitalReading  # noqa: PLC0415

    readings = (
        VitalReading.objects.filter(pregnancy=pregnancy, blood_glucose__isnull=False)
        .only("id", "recorded_at", "blood_glucose", "glucose_context", "source", "pregnancy_id")
        .order_by(*NEWEST_FIRST)[:3]
    )
    labs = (
        LabResult.objects.filter(
            pregnancy=pregnancy, organization_id=organization_id, analyte__in=catalogue.GLUCOSE_ANALYTES
        )
        .only("id", "analyte", "value", "unit", "collected_on", "glucose_context")
        .order_by("-collected_on", "-created_at")[:3]
    )
    return {
        "glucose_readings": [
            {
                "id": str(r.pk),
                "recorded_at": r.recorded_at,
                "blood_glucose_mg_dl": int(r.blood_glucose) if r.blood_glucose is not None else None,
                "glucose_context": r.glucose_context or None,
                "source": r.source,
            }
            for r in readings
        ],
        "glucose_lab_results": [
            {
                "id": str(lab.pk),
                "analyte": lab.analyte,
                "value": f"{lab.value:f}",
                "unit": lab.unit,
                "collected_on": lab.collected_on,
                "glucose_context": lab.glucose_context or None,
            }
            for lab in labs
        ],
        "note": "Possible evidence only: a glucose value never marks the screen done or classifies it.",
    }


def _context(spec: ReminderSpec, pregnancy, rows, organization_id) -> dict:
    if spec.code == catalogue.GDM_SCREEN:
        return _gdm_context(pregnancy, organization_id)
    if spec.code == catalogue.ASPIRIN_REVIEW:
        answers = catalogue.high_risk_answers(pregnancy)
        return {
            "high_risk_factors": [{"field": f, "label": catalogue.FACTOR_LABELS[f]} for f in answers["present"]],
            "unanswered_factors": [{"field": f, "label": catalogue.FACTOR_LABELS[f]} for f in answers["unanswered"]],
        }
    if spec.code == catalogue.TD_VACCINATION:
        doses = [r for r in rows if r.action == catalogue.ACTION_DONE]
        return {
            "doses": [
                {"dose_number": r.dose_number, "done_on": r.done_on, "next_due_on": r.next_due_on}
                for r in sorted(doses, key=lambda r: (r.done_on or date.min, r.created_at))
            ]
        }
    return {}


def open_tasks_by_code(pregnancy) -> dict[str, dict]:
    """The open task a clinician made from each reminder (at most one)."""
    from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask  # noqa: PLC0415

    tasks = ClinicalTask.objects.filter(
        pregnancy=pregnancy, source=ClinicalTask.SOURCE_REMINDER, status=ClinicalTask.STATUS_OPEN
    ).only("id", "source_code", "status", "due_at", "priority")
    return {
        t.source_code: {"id": str(t.pk), "status": t.status, "priority": t.priority, "due_at": t.due_at} for t in tasks
    }


def _screening_context(pregnancy, delivered_at) -> dict:
    """The depression screen's context: her screenings' dates per phase (no
    answers, no scores -- those are on the screening, for clinicians)."""
    from momcare_platform.modules.pregnancy.mental_health.models import MentalHealthScreening  # noqa: PLC0415

    rows = list(
        MentalHealthScreening.objects.filter(pregnancy=pregnancy)
        .only("id", "instrument", "completed_at", "phase", "pregnancy_id")
        .order_by("-completed_at")
    )
    return {
        "screenings": [
            {"id": str(r.pk), "instrument": r.instrument, "completed_at": r.completed_at, "phase": r.phase}
            for r in rows
        ],
        "phase": "postnatal" if delivered_at is not None else "antenatal",
        "postnatal_due_from_day": catalogue.POSTNATAL_SCREEN_FROM_DAY,
        "screened_this_phase": any(
            (delivered_at is None and r.completed_at is not None)
            or (delivered_at is not None and r.completed_at >= delivered_at)
            for r in rows
        ),
    }


def reminder_payload(
    spec, pregnancy, rows, *, today, organization_id, open_task=None, screening_details: bool = True
) -> dict:
    """``screening_details=False`` (a non-clinician, or the screening feature
    off) keeps the depression screen's state but not its record: which
    screenings she had and when, and the clinicians' actions and notes. The
    screenings themselves are clinicians only (review batch 34: a hospital
    admin refused them there read them here)."""
    birth = pregnancy.birth
    delivered_at = birth.delivered_at if birth is not None else None
    context = (
        _screening_context(pregnancy, delivered_at)
        if spec.phase == catalogue.PHASE_BOTH
        else _context(spec, pregnancy, rows, organization_id)
    )
    current = rows
    if spec.phase == catalogue.PHASE_BOTH and delivered_at is not None:
        current = [r for r in rows if r.created_at >= delivered_at]
    latest = current[0] if current else None
    state, reason = state_of(
        spec,
        pregnancy,
        latest,
        today,
        delivered_on=birth.delivered_on if birth is not None else None,
        screened=bool(context.get("screened_this_phase")),
    )
    history = [action_payload(r) for r in rows]
    if spec.code == catalogue.EPDS_SCREEN and not screening_details:
        context = {key: value for key, value in context.items() if key != "screenings"}
        latest, history = None, []
    return {
        "code": spec.code,
        "label": spec.label,
        "purpose": spec.purpose,
        "state": state,
        "reason": reason,
        "window": _window(spec, pregnancy),
        "care_activity": spec.care_activity,
        "context": context,
        "current_action": action_payload(latest) if latest else None,
        "history": history,
        "open_task": open_task,
        "never_does": spec.never_does,
        "sources": list(spec.sources),
        "phase": spec.phase,
        "actions_allowed": not antenatal_after_birth(spec, pregnancy),
    }


def pnc_contact_payload(pregnancy, *, now) -> dict:
    """Phase 18 (design C5 ``pnc_contact_due``): the postnatal contacts as a
    reminder row. Derived from the WHO postnatal schedule and closed only by a
    postnatal visit -- there is no action to record on it."""
    from momcare_platform.modules.pregnancy.delivery import pnc_schedule  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.delivery import services as delivery  # noqa: PLC0415

    birth = pregnancy.birth
    rows = delivery.pnc_rows(pregnancy, birth, delivery.pnc_visits(pregnancy), now=now) if birth else []
    nxt = pnc_schedule.next_contact(rows)
    if not pregnancy.is_active:
        state, reason = catalogue.NOT_APPLICABLE, "The episode has ended."
    elif birth is None:
        state, reason = catalogue.NOT_YET, "After the birth is recorded."
    elif nxt is None:
        state, reason = catalogue.DONE, "Every postnatal contact is settled."
    elif nxt["status"] in (pnc_schedule.DUE, pnc_schedule.OVERDUE):
        state = catalogue.OVERDUE if nxt["status"] == pnc_schedule.OVERDUE else catalogue.DUE
        reason = f"Postnatal contact {nxt['number']}: {nxt['label'].lower()}."
    else:
        state, reason = catalogue.NOT_YET, f"Next: postnatal contact {nxt['number']} ({nxt['label'].lower()})."
    return {
        "code": catalogue.PNC_CONTACT_DUE,
        "label": "WHO postnatal contact",
        "purpose": "At least four postnatal contacts: within 24 hours, at 48-72 hours, on days 7-14 and in week 6. "
        "Closed by recording a postnatal visit.",
        "state": state,
        "reason": reason,
        "window": None,
        "care_activity": "postnatal_contact_due",
        "context": {
            "next_contact": (
                {"number": nxt["number"], "label": nxt["label"], "status": nxt["status"], **nxt["window"]}
                if nxt
                else None
            )
        },
        "current_action": None,
        "history": [],
        "open_task": None,
        "never_does": "Derived from her visits; nothing to record here.",
        "sources": ["WHO-PNC22"],
        "phase": "postnatal",
        "actions_allowed": False,
    }


def reminders_for(pregnancy, *, today: date, organization_id, screening_details: bool = True) -> dict:
    grouped = actions_by_code(pregnancy, organization_id)
    tasks = open_tasks_by_code(pregnancy)
    age = calculate_gestational_age(pregnancy.edd, today) if pregnancy.edd else None
    return {
        "pregnancy_id": str(pregnancy.pk),
        "as_of": today,
        "gestational_age": {"weeks": age.weeks, "days": age.days, "display": str(age)} if age else None,
        "phase": pregnancy.phase,
        "reminders": [
            *(
                reminder_payload(
                    spec,
                    pregnancy,
                    grouped.get(spec.code, []),
                    today=today,
                    organization_id=organization_id,
                    open_task=tasks.get(spec.code),
                    screening_details=screening_details,
                )
                for spec in catalogue.REMINDERS
            ),
            pnc_contact_payload(pregnancy, now=timezone.now()),
        ],
        "sources": catalogue.SOURCES,
        "affects_risk_score": False,
        "never_prescribes": True,
        "clinical_review": "Not reviewed by an obstetrician.",
    }


# ── Recording an action ──────────────────────────────────────────────────────


def antenatal_after_birth(spec: ReminderSpec, pregnancy) -> bool:
    """An antenatal-only reminder once she has given birth (the episode stays
    active postnatally): nothing may be recorded on it or made a task of it
    (review batch 46: a GDM screen recorded "deferred" after the birth read as
    deferred instead of not applicable)."""
    return spec.phase == catalogue.PHASE_ANTENATAL and pregnancy.birth is not None


POSTNATAL_REFUSAL = "This reminder is for pregnancy; she has given birth."


def record_action(pregnancy, spec: ReminderSpec, data: dict, *, by, today: date) -> ClinicalReminderAction:
    """Append one clinician action. Writes nothing else: no medicine, no
    order, no task."""
    if not pregnancy.is_active:
        raise ReminderError(
            "Reminders can only be acted on for an active pregnancy.", code="pregnancy_not_active", status=409
        )
    if antenatal_after_birth(spec, pregnancy):
        raise ReminderError(POSTNATAL_REFUSAL, code="postnatal_phase", status=409)
    action = data["action"]
    done_on = data.get("done_on")
    if action == catalogue.ACTION_DONE and done_on is None:
        done_on = today
    if done_on is not None and spec.code != catalogue.TD_VACCINATION:
        start = pregnancy.lmp or (
            pregnancy.edd - timedelta(days=PREGNANCY_LENGTH_DAYS) if pregnancy.edd is not None else None
        )
        if start is not None and done_on < start:
            raise ReminderError(
                "It cannot be done before this pregnancy began.", code="before_pregnancy", field="done_on"
            )
    deferred_until = data.get("deferred_until")
    postnatal_screen = spec.phase == catalogue.PHASE_BOTH and pregnancy.birth is not None
    if (
        deferred_until is not None
        and pregnancy.edd is not None
        and deferred_until > pregnancy.edd
        and not postnatal_screen  # after the birth the screen is deferred past the EDD by nature
    ):
        raise ReminderError(
            "That is after her due date: record it as not indicated or declined instead.",
            code="deferred_past_edd",
            field="deferred_until",
        )
    with transaction.atomic():
        return ClinicalReminderAction.objects.create(
            organization_id=pregnancy.patient.organization_id,
            patient_id=pregnancy.patient_id,
            pregnancy=pregnancy,
            code=spec.code,
            action=action,
            done_on=done_on if action == catalogue.ACTION_DONE else None,
            deferred_until=deferred_until if action == catalogue.ACTION_DEFERRED else None,
            dose_number=data.get("dose_number") if action == catalogue.ACTION_DONE else None,
            next_due_on=data.get("next_due_on") if action == catalogue.ACTION_DONE else None,
            lab_result=data.get("lab_result"),
            note=data.get("note", ""),
            recorded_by=by,
        )
