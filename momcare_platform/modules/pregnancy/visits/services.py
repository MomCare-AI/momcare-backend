"""Recording and correcting an antenatal visit (Phase 16, design C2)."""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common.obstetrics import PREGNANCY_LENGTH_DAYS, calculate_gestational_age
from momcare_platform.modules.pregnancy.appointments import services as appointment_services
from momcare_platform.modules.pregnancy.appointments.models import Appointment
from momcare_platform.modules.pregnancy.visits.contacts import default_contact_number
from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit
from momcare_platform.modules.pregnancy.vitals.models import VitalReading
from momcare_platform.modules.pregnancy.vitals.services import record_manual_reading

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
    "notes",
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


def record_visit(pregnancy, data: dict, *, vitals: dict | None, by) -> tuple[ClinicalVisit, dict | None]:
    """Save a visit; its vitals (if any) become one staff reading through
    ``record_manual_reading`` in the same transaction, so that reading is
    scored by the normal signal -- exactly one reading and one assessment.
    Returns the visit and the reading's risk block (None without vitals)."""
    if not pregnancy.is_active:
        raise VisitError("Visits can only be recorded against an active pregnancy.", code="pregnancy_not_active")
    visited_at = data.get("visited_at") or timezone.now()
    start = pregnancy.lmp or (pregnancy.edd - timedelta(days=PREGNANCY_LENGTH_DAYS) if pregnancy.edd else None)
    if start is not None and visit_day(visited_at) < start:
        raise VisitError("A visit cannot be before this pregnancy began.", code="before_pregnancy", field="visited_at")

    patient = pregnancy.patient
    with transaction.atomic():
        _check_appointment(data.get("appointment"), pregnancy, by=by)
        reading, risk = None, None
        if vitals:
            reading, risk = record_manual_reading(
                pregnancy,
                {**vitals, "source": VitalReading.SOURCE_MANUAL, "recorded_at": visited_at},
                by=by,
            )
        contact_number = data.get("contact_number")
        if contact_number is None:
            contact_number = default_contact_number(calculate_gestational_age(pregnancy.edd, visit_day(visited_at)))
        visit = ClinicalVisit.objects.create(
            organization_id=patient.organization_id,
            patient=patient,
            pregnancy=pregnancy,
            location_id=patient.location_id,
            kind=ClinicalVisit.KIND_ANC,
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
