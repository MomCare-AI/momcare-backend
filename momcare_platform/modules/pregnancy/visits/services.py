"""Recording and correcting an antenatal visit (Phase 16, design C2), and the
WHO contact schedule built from the visits (Phase 17, design C1)."""

from __future__ import annotations

from datetime import date, timedelta

from django.db import connection, transaction
from django.db.models import DateField, Exists, ExpressionWrapper, F, OuterRef, Q, Subquery
from django.db.models.functions import Least, TruncDate
from django.utils import timezone

from momcare_platform.core.common.obstetrics import PREGNANCY_LENGTH_DAYS, calculate_gestational_age
from momcare_platform.core.common.people import written_elsewhere
from momcare_platform.core.common.timezones import days_from_today, with_today
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.appointments import services as appointment_services
from momcare_platform.modules.pregnancy.appointments.models import Appointment
from momcare_platform.modules.pregnancy.delivery import pnc_schedule
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord
from momcare_platform.modules.pregnancy.visits import schedule
from momcare_platform.modules.pregnancy.visits.contacts import default_contact_number
from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit
from momcare_platform.modules.pregnancy.vitals.models import VitalReading
from momcare_platform.modules.pregnancy.vitals.services import record_manual_reading

# Phase 18 (design C3): what only a postnatal visit records.
PNC_FIELDS = (
    "uterus",
    "lochia",
    "perineum",
    "breasts",
    "breastfeeding",
    "mood",
    "newborn_checks",
    "fp_counselling_done",
    "fp_method_chosen",
)
# The visit's own fields a clinician may correct within the 24-hour window.
# Not the reading (immutable like every reading), not when or for which
# appointment the visit happened.
EDITABLE_FIELDS = (
    "contact_number",
    "weight_kg",
    "fundal_height_cm",
    "fetal_heart_rate_bpm",
    "fetal_heart_not_heard",
    "fetal_movements",
    "presentation",
    "oedema",
    "urine_protein",
    "urine_glucose",
    # Phase 17: the WHO contact checklist (codes in schedule.CHECKLIST).
    "checklist",
    "notes",
    # Phase 18 (design C3): the postnatal contact's findings.
    *PNC_FIELDS,
)
# The antenatal-only measurements (refused on a postnatal visit).
ANC_FIELDS = (
    "fundal_height_cm",
    "fetal_heart_rate_bpm",
    "fetal_heart_not_heard",
    "fetal_movements",
    "presentation",
    "checklist",
)


class VisitError(Exception):
    def __init__(self, message: str, *, code: str, status: int = 400, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field


def visit_day(visited_at):
    return timezone.localtime(visited_at).date()


def _check_appointment(appointment: Appointment | None, pregnancy, *, by) -> None:
    """A booked appointment of hers is completed by the visit (the existing
    service, its own rules); one already completed is only linked."""
    if appointment is None:
        return
    if appointment.patient_id != pregnancy.patient_id:
        raise VisitError("That appointment is not hers.", code="appointment_mismatch", field="appointment")
    if appointment.status == Appointment.STATUS_COMPLETED:
        return
    if appointment.status != Appointment.STATUS_BOOKED:
        raise VisitError(
            "Only a booked or completed appointment can be linked to a visit.",
            code="appointment_not_bookable",
            field="appointment",
        )
    try:
        appointment_services.complete(appointment, by=by)
    except appointment_services.AppointmentError as exc:
        raise VisitError(str(exc), code="appointment_not_completable", field="appointment") from exc


def _check_phase(pregnancy, kind: str, visited_at) -> None:
    """An antenatal visit happens before the birth, a postnatal one after it
    (Phase 18, design X1): the recorded birth decides."""
    birth = pregnancy.birth
    if kind == ClinicalVisit.KIND_PNC:
        if birth is None:
            raise VisitError(
                "Record the birth first: a postnatal visit follows a recorded birth.",
                code="no_birth_record",
                status=409,
            )
        if visited_at < birth.delivered_at:
            raise VisitError("A postnatal visit cannot be before the birth.", code="before_birth", field="visited_at")
    elif birth is not None and visited_at >= birth.delivered_at:
        raise VisitError(
            "The birth is recorded: a visit after it is a postnatal visit (kind pnc).",
            code="postnatal_phase",
            status=409,
            field="kind",
        )


def _lock_episode(pregnancy) -> None:
    """FOR KEY SHARE on her pregnancy (conflicts only with FOR UPDATE, like the
    alert raisers' lock), then its status and birth record read fresh."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT status FROM patients_pregnancy WHERE id = %s FOR KEY SHARE", [pregnancy.pk])
        row = cursor.fetchone()
    if row is not None:
        pregnancy.status = row[0]
    pregnancy._state.fields_cache.pop("birth_record", None)  # the reverse one-to-one, read again


def record_visit(pregnancy, data: dict, *, vitals: dict | None, by) -> tuple[ClinicalVisit, dict | None]:
    """Save a visit; its vitals (if any) become one staff reading through
    ``record_manual_reading`` in the same transaction, so that reading is
    scored by the normal signal -- exactly one reading and one assessment.
    Returns the visit and the reading's risk block (None without vitals).

    Phase 18: ``kind`` is ``anc`` (before the birth) or ``pnc`` (after it);
    postnatal vitals are scored by the same, unchanged engine (design X3)."""
    kind = data.get("kind") or ClinicalVisit.KIND_ANC
    visited_at = data.get("visited_at") or timezone.now()
    patient = pregnancy.patient
    with transaction.atomic():
        # The episode and its birth are re-read under a key-share lock: the
        # birth record and the discharge lock the same row FOR UPDATE, so a
        # visit never lands after a birth or on an ended episode saved meanwhile.
        _lock_episode(pregnancy)
        if not pregnancy.is_active:
            raise VisitError("Visits can only be recorded against an active pregnancy.", code="pregnancy_not_active")
        start = pregnancy.lmp or (pregnancy.edd - timedelta(days=PREGNANCY_LENGTH_DAYS) if pregnancy.edd else None)
        if start is not None and visit_day(visited_at) < start:
            raise VisitError(
                "A visit cannot be before this pregnancy began.", code="before_pregnancy", field="visited_at"
            )
        _check_phase(pregnancy, kind, visited_at)
        _check_appointment(data.get("appointment"), pregnancy, by=by)
        reading, risk = None, None
        if vitals:
            reading, risk = record_manual_reading(
                pregnancy,
                {**vitals, "source": VitalReading.SOURCE_MANUAL, "recorded_at": visited_at},
                by=by,
            )
        contact_number = data.get("contact_number")
        if contact_number is None and kind == ClinicalVisit.KIND_PNC:
            contact_number = pnc_schedule.default_contact_number(pregnancy.delivered_at, visited_at)
        elif contact_number is None:
            contact_number = default_contact_number(calculate_gestational_age(pregnancy.edd, visit_day(visited_at)))
        visit = ClinicalVisit.objects.create(
            organization_id=patient.organization_id,
            patient=patient,
            pregnancy=pregnancy,
            location_id=patient.location_id,
            kind=kind,
            visited_at=visited_at,
            contact_number=contact_number,
            appointment=data.get("appointment"),
            reading=reading,
            recorded_by=by,
            **{field: data[field] for field in EDITABLE_FIELDS if field in data and field != "contact_number"},
        )
    return visit, risk


def update_visit(visit: ClinicalVisit, changes: dict, *, by) -> ClinicalVisit:
    if not visit.is_editable:
        raise VisitError(
            "A visit can be corrected for 24 hours after it was recorded; this one is now read-only.",
            code="visit_locked",
            status=409,
        )
    if written_elsewhere(visit.recorded_by_id, visit.organization_id):
        # Recorded at the hospital she was transferred from: that hospital's
        # record, not this one's to rewrite (the 24 h window can span a transfer).
        raise VisitError(
            "This visit was recorded at another hospital before her transfer; it cannot be corrected here.",
            code="recorded_elsewhere",
            status=409,
        )
    with transaction.atomic():
        locked = ClinicalVisit.objects.select_for_update().get(pk=visit.pk)
        fields = []
        for field in EDITABLE_FIELDS:
            if field in changes:
                setattr(locked, field, changes[field])
                fields.append(field)
        if fields:
            locked.updated_by = by
            locked.save(update_fields=[*fields, "updated_by", "updated_at"])
    return locked


# ── The WHO contact schedule (Phase 17, design C1) ───────────────────────────


def booked_on(pregnancy, visits) -> date:
    """Her first contact at this hospital: the earlier of the day the
    pregnancy was opened here (onboarding takes the first-visit labs, D20) and
    her earliest visit."""
    opened = timezone.localtime(pregnancy.created_at).date()
    days = [opened, *(visit_day(v.visited_at) for v in visits)]
    return min(days)


def visit_facts(visits, readings_by_id: dict | None = None) -> list[schedule.VisitFact]:
    readings_by_id = readings_by_id or {}
    facts = []
    for visit in visits:
        reading = readings_by_id.get(visit.reading_id)
        facts.append(
            schedule.VisitFact(
                id=str(visit.pk),
                contact_number=visit.contact_number,
                visited_on=visit_day(visit.visited_at),
                checklist=visit.checklist or {},
                blood_pressure=bool(
                    reading is not None and reading.systolic_bp is not None and reading.diastolic_bp is not None
                ),
                weight=visit.weight_kg is not None,
            )
        )
    return facts


def anc_visits(pregnancy):
    """Her antenatal visits on this pregnancy, oldest first (one query)."""
    return list(
        ClinicalVisit.objects.filter(pregnancy=pregnancy, kind=ClinicalVisit.KIND_ANC)
        .only("id", "contact_number", "visited_at", "checklist", "reading_id", "weight_kg", "pregnancy_id")
        .order_by("visited_at", "id")
    )


def contact_rows(pregnancy, visits, *, today: date, readings_by_id: dict | None = None) -> list[dict]:
    """Phase 18: the antenatal schedule ends at the recorded birth (design X1)
    -- statuses are taken on the birth day and anything still open becomes
    ``not_applicable``, exactly as for an ended pregnancy."""
    born_on = pregnancy.delivered_on
    return schedule.contact_statuses(
        edd=pregnancy.edd,
        today=today,
        visits=visit_facts(visits, readings_by_id),
        booked_on=booked_on(pregnancy, visits),
        ended_on=born_on or pregnancy.outcome_date,
        is_active=pregnancy.is_active and born_on is None,
    )


def _closes_on(window: schedule.Window):
    """The day a contact's due window closes, as SQL over the pregnancy's EDD."""
    return ExpressionWrapper(
        F("edd") - timedelta(days=PREGNANCY_LENGTH_DAYS - window.due_until), output_field=DateField()
    )


def pregnancies_with_overdue_contact(pregnancies, *, today: date | None = None):
    """``schedule.contact_statuses`` gives ``overdue`` for some contact, written
    as SQL so the care activity and its dashboard count stay one query each (a
    test checks the two agree on every boundary). Active pregnancies with an
    EDD only.

    Per contact with a non-empty overdue window ``[lo, hi)`` (GA days): her
    gestational age today is in it, no visit holds this or a later contact,
    and she was first seen here before its due window closed (otherwise it is
    "missed before booking", not overdue)."""
    first_visit_day = Subquery(
        ClinicalVisit.objects.filter(pregnancy=OuterRef("pk"), kind=ClinicalVisit.KIND_ANC)
        .order_by("visited_at")
        .annotate(day=TruncDate("visited_at"))
        .values("day")[:1],
        output_field=DateField(),
    )
    condition = Q()
    for window in schedule.WINDOWS:
        overdue = window.overdue_days
        if overdue is None:
            continue
        lo, hi = overdue
        # GA(today) = today - (edd - 280), so lo <= GA < hi is a range of EDDs.
        in_window = Q(edd__lte=days_from_today(PREGNANCY_LENGTH_DAYS - lo))
        if hi is not None:
            in_window &= Q(edd__gt=days_from_today(PREGNANCY_LENGTH_DAYS - hi))
        held = ClinicalVisit.objects.filter(
            pregnancy=OuterRef("pk"), kind=ClinicalVisit.KIND_ANC, contact_number__gte=window.number
        )
        condition |= in_window & ~Exists(held) & Q(_booked_on__lt=_closes_on(window))
    return (
        # Review batch 59: "today" is her branch's date per row (``with_today``).
        with_today(pregnancies.filter(status=Pregnancy.STATUS_ACTIVE, edd__isnull=False), today)
        # Phase 18: after the birth no antenatal contact is overdue.
        .exclude(Exists(BirthRecord.objects.filter(pregnancy=OuterRef("pk"))))
        .annotate(_booked_on=Least(TruncDate("created_at"), first_visit_day))
        .filter(condition)
    )


def patients_with_overdue_anc_contact(queryset, today: date | None = None):
    """``?care_activity=anc_contact_overdue`` and its dashboard count (resolved
    from core.patients via importlib): patients whose active pregnancy has an
    overdue WHO contact today."""
    overdue = pregnancies_with_overdue_contact(Pregnancy.objects.filter(patient=OuterRef("pk")), today=today)
    return queryset.filter(Exists(overdue))
