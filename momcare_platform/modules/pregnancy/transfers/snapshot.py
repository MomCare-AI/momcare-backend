"""The sending hospital's frozen copy of her record (Phase 11, builder's call).

Built inside the acceptance transaction, *before* anything moves, under the
bypass (the whole acceptance is a sanctioned cross-tenant step). Written with
``organization = sender`` and never updated afterwards, so the sender sees
exactly what it held up to the transfer and nothing after it.

Deliberately not copied:

- **document bytes.** The sender keeps each document's metadata (what, when,
  how big), not the file and not a signed link to it: the file now belongs to
  the receiving hospital's record, and a link would be live access to another
  tenant's storage after the transfer -- the thing this design rules out.
- **free-text OCR lines** of documents, for the same reason.
- **the AI summary.** It is regenerated from her record; a copy would be a
  stale machine paraphrase of the data already in the snapshot.

Everything is plain JSON (decimals as strings, dates as ISO text) so the copy
never depends on today's model code being able to read yesterday's rows.
"""

from __future__ import annotations

import datetime as dt
import uuid
from contextvars import ContextVar
from decimal import Decimal

from django.apps import apps

from momcare_platform.modules.pregnancy.transfers.models import (
    PatientTransfer,
    TransferredPatientSnapshot,
    TransferSnapshotItem,
)

READING_FIELDS = (
    "recorded_at",
    "source",
    "systolic_bp",
    "diastolic_bp",
    "heart_rate",
    "body_temp_f",
    "hemoglobin",
    "blood_glucose",
    "glucose_context",
    "spo2",
    "respiratory_rate",
    "stress_score",
    "phys_activity_score",
    "steps",
    "sleep_minutes",
    "window_start",
    "window_end",
    "window_quality",
)
ASSESSMENT_FIELDS = (
    "final_risk_level",
    "risk_level",
    "model_level",
    "safety_net_level",
    "final_source",
    "confidence",
    "flagged_for_review",
    "review_status",
    "confirmed_risk_level",
    "safety_net_reasons",
)


def plain(value):
    """A JSON-safe copy of one model value."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    return value


def pick(obj, fields) -> dict:
    """``fields`` of ``obj`` that the model actually has, JSON-safe."""
    return {name: plain(getattr(obj, name)) for name in fields if hasattr(obj, name)}


# The hospital whose snapshot is being built (review batch 64): the snapshot
# is built under the acceptance's bypass, so a second transfer (A -> B -> C)
# copied A's staff names into B's permanent copy. A name is kept only for a
# person of the sending hospital; anyone else's entry reads unnamed.
_SENDER: ContextVar = ContextVar("transfer_snapshot_sender", default=None)


def _name(user) -> str:
    if user is None:
        return ""
    sender = _SENDER.get()
    if sender is not None and user.organization_id != sender:
        return ""
    return user.get_full_name() or user.email


def _staff_name(staff) -> str:
    return _name(staff.user) if staff is not None and staff.user_id else ""


def mask_national_id(value: str | None) -> str:
    if not value:
        return ""
    return "*" * max(len(value) - 4, 0) + value[-4:]


def identity(patient) -> dict:
    return {
        "first_name": patient.first_name,
        "last_name": patient.last_name,
        "date_of_birth": plain(patient.date_of_birth),
        "national_id": patient.national_id or "",
        "mrn": patient.mrn or "",
        "phone": patient.phone,
        "blood_group": patient.blood_group,
        "food_allergies": plain(patient.food_allergies),
        "dietary_preference": patient.dietary_preference,
        "address": {
            "address_line1": patient.address_line1,
            "address_line2": patient.address_line2,
            "city": patient.city,
            "state": patient.state,
            "postal_code": patient.postal_code,
            "country": patient.country,
        },
        "location": {"id": str(patient.location_id), "name": patient.location.name},
        "secondary_provider": ({"name": patient.secondary_provider.name} if patient.secondary_provider_id else None),
        "is_active": patient.is_active,
        "enrolled_at": plain(patient.created_at),
    }


def _pregnancies(pregnancies) -> list[dict]:
    rows = []
    for p in pregnancies:
        rows.append(
            {
                "id": str(p.id),
                "status": p.status,
                "lmp": plain(p.lmp),
                "edd": plain(p.edd),
                "edd_source": getattr(p, "edd_source", ""),
                "gravida": p.gravida,
                "para": p.para,
                "outcome_date": plain(p.outcome_date),
                "notes": p.notes,
                "care_team": {
                    "provider": _staff_name(p.provider),
                    "nurse": _staff_name(p.nurse),
                    "care_manager": _staff_name(p.care_manager),
                },
                "risk_factors": {
                    name: getattr(p, name)
                    for name in (
                        "previous_c_section",
                        "previous_preeclampsia",
                        "previous_gestational_diabetes",
                        "previous_preterm_birth",
                        "chronic_hypertension",
                        "diabetes",
                        "multiple_pregnancy",
                        # Phase 16 (C6).
                        "previous_pph",
                        "previous_stillbirth",
                        "chronic_kidney_disease",
                        "autoimmune_disease",
                    )
                    if hasattr(p, name)
                },
                "previous_birth_date": plain(getattr(p, "previous_birth_date", None)),
                "height_cm": plain(getattr(p, "height_cm", None)),
                "pre_pregnancy_weight_kg": plain(getattr(p, "pre_pregnancy_weight_kg", None)),
                "pre_pregnancy_weight_source": getattr(p, "pre_pregnancy_weight_source", ""),
                "created_at": plain(p.created_at),
            }
        )
    return rows


def _risk_summary(assessments) -> dict:
    counts = {"low": 0, "medium": 0, "high": 0}
    latest = None
    for a in assessments:
        level = a.final_risk_level
        if level in counts:
            counts[level] += 1
        if latest is None or a.assessed_at > latest.assessed_at:
            latest = a
    return {
        "assessment_count": sum(counts.values()),
        "by_final_level": counts,
        "latest": ({"assessed_at": plain(latest.assessed_at), **pick(latest, ASSESSMENT_FIELDS)} if latest else None),
    }


def build_snapshot(transfer: PatientTransfer, patient, *, at) -> TransferredPatientSnapshot:
    """Copy what the sender holds about her into its own tenant. Caller holds
    the bypass and the open transaction."""
    token = _SENDER.set(transfer.from_organization_id)
    try:
        return _build_snapshot(transfer, patient, at=at)
    finally:
        _SENDER.reset(token)


def _build_snapshot(transfer: PatientTransfer, patient, *, at) -> TransferredPatientSnapshot:
    Pregnancy = apps.get_model("patients", "Pregnancy")
    VitalReading = apps.get_model("monitoring", "VitalReading")
    RiskAssessment = apps.get_model("monitoring", "RiskAssessment")
    Alert = apps.get_model("alerts", "Alert")
    CarePlan = apps.get_model("care_plans", "CarePlan")
    MediaAsset = apps.get_model("media", "MediaAsset")
    LabResult = apps.get_model("labs", "LabResult")
    LabReview = apps.get_model("labs", "LabReview")
    SymptomReport = apps.get_model("symptoms", "SymptomReport")
    MedicationSchedule = apps.get_model("adherence", "MedicationSchedule")
    PatientInstruction = apps.get_model("guidance", "PatientInstruction")
    Appointment = apps.get_model("appointments", "Appointment")
    MonitoringNote = apps.get_model("clinical_notes", "MonitoringNote")
    DataBound = apps.get_model("monitoring", "DataBound")
    PatientConsent = apps.get_model("patients", "PatientConsent")
    EmergencyContact = apps.get_model("patients", "EmergencyContact")

    pregnancies = list(
        Pregnancy.objects.filter(patient=patient)
        .select_related("provider__user", "nurse__user", "care_manager__user")
        .order_by("created_at")
    )
    pregnancy_ids = [p.id for p in pregnancies]
    assessments = list(RiskAssessment.objects.filter(pregnancy_id__in=pregnancy_ids))
    by_reading = {a.reading_id: a for a in assessments if a.reading_id}

    alerts = [
        {
            "id": str(a.id),
            "source": a.source,
            "level": a.level,
            "status": a.status,
            "tier": a.tier,
            "raised_at": plain(a.raised_at),
            "acknowledged_at": plain(a.acknowledged_at),
            "acknowledged_by": _name(a.acknowledged_by),
            "resolved_at": plain(a.resolved_at),
            "resolution": a.resolution,
            "reasons": a.reasons,
        }
        # Never a mental-health alert: it says how she answered the self-harm
        # question, and screenings stay out of the sender's copy (design 4.2).
        for a in Alert.objects.filter(pregnancy_id__in=pregnancy_ids)
        .exclude(source=Alert.SOURCE_MENTAL_HEALTH)
        .select_related("assessment", "acknowledged_by")
        .order_by("raised_at")
    ]
    care_plans = [
        {
            "id": str(c.id),
            "pregnancy_id": str(c.pregnancy_id),
            "month_number": c.month_number,
            "period_start": plain(c.period_start),
            "period_end": plain(c.period_end),
            "status": c.status,
            "reviewed_at": plain(c.reviewed_at),
            "finalized_at": plain(c.finalized_at),
        }
        for c in CarePlan.objects.filter(pregnancy_id__in=pregnancy_ids).order_by("period_start")
    ]
    documents = [
        {
            "id": str(d.id),
            "category": d.category,
            "purpose": d.purpose,
            "description": d.description,
            "mime_type": d.mime_type,
            "size_bytes": d.size_bytes,
            "page_count": d.page_count,
            "original_filename": d.original_filename,
            "uploaded_at": plain(d.created_at),
            "is_deleted": d.is_deleted,
            # Metadata only: no file, no link (see the module docstring).
            "file_available": False,
        }
        for d in MediaAsset.objects.filter(patient=patient).order_by("created_at")
    ]
    lab_results = [
        {
            **pick(
                r,
                (
                    "analyte",
                    "value",
                    "unit",
                    "original_value",
                    "original_unit",
                    "reference_low",
                    "reference_high",
                    "reference_text",
                    "collected_on",
                    "glucose_context",
                    "verified_at",
                ),
            ),
            "verified_by": _name(r.verified_by),
        }
        for r in LabResult.objects.filter(patient=patient).select_related("verified_by").order_by("collected_on")
    ]
    lab_reviews = [
        pick(r, ("source", "status", "reviewed_at", "reject_reason", "created_at"))
        for r in LabReview.objects.filter(patient=patient).order_by("created_at")
    ]
    symptoms = [
        pick(s, ("signs", "note", "severity", "reported_at"))
        for s in SymptomReport.objects.filter(patient=patient).order_by("reported_at")
    ]
    medicines = [
        {
            **pick(m, ("times", "start_date", "end_date", "is_active")),
            "medication": m.medication.text,
        }
        for m in MedicationSchedule.objects.filter(pregnancy_id__in=pregnancy_ids).select_related("medication")
    ]
    instructions = [
        {**pick(i, ("category", "text", "created_at", "read_at", "is_active")), "by": _name(i.created_by)}
        for i in PatientInstruction.objects.filter(patient=patient).select_related("created_by").order_by("created_at")
    ]
    appointments = [
        {
            **pick(a, ("appointment_type", "starts_at", "ends_at", "status", "reason", "cancel_reason")),
            "location": a.location.name,
            "staff": _staff_name(a.staff),
        }
        # Bookings stay with the hospital that made them (KEPT_WITH_SENDER):
        # only the sender's own, never an earlier hospital's (review batch 64).
        for a in Appointment.objects.filter(patient=patient, organization_id=transfer.from_organization_id)
        .select_related("location", "staff__user")
        .order_by("starts_at")
    ]
    notes = [
        {**pick(n, ("note", "created_at")), "by": _name(n.added_by)}
        for n in MonitoringNote.objects.filter(patient=patient).select_related("added_by").order_by("created_at")
    ]
    bounds = [
        pick(b, ("metric", "normal_min", "normal_max", "updated_at"))
        for b in DataBound.objects.filter(patient=patient).order_by("metric")
    ]
    consents = [
        pick(c, ("purpose", "status", "updated_at"))
        for c in PatientConsent.objects.filter(patient=patient).order_by("purpose")
    ]
    contacts = [
        pick(c, ("name", "relation", "phone", "email", "is_primary", "is_active"))
        for c in EmergencyContact.objects.filter(patient=patient).order_by("created_at")
    ]
    # Phase 16: her antenatal visits, as summaries (the measurements; the
    # visit's vitals are the linked reading, copied with the readings below).
    ClinicalVisit = apps.get_model("visits", "ClinicalVisit")
    visits = [
        {
            **pick(
                v,
                (
                    "kind",
                    "visited_at",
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
                    # Phase 18: a postnatal contact's findings.
                    "uterus",
                    "lochia",
                    "perineum",
                    "breasts",
                    "breastfeeding",
                    "mood",
                    "newborn_checks",
                    "fp_counselling_done",
                    "fp_method_chosen",
                ),
            ),
            "pregnancy_id": str(v.pregnancy_id),
            "reading_id": str(v.reading_id) if v.reading_id else None,
            "by": _name(v.recorded_by),
        }
        for v in ClinicalVisit.objects.filter(pregnancy_id__in=pregnancy_ids)
        .select_related("recorded_by")
        .order_by("visited_at")
    ]

    # Phase 18 (design 4.2): the birth record and its babies are copied; her
    # mental-health screenings are NOT (a hospital no longer caring for her
    # keeps no copy of her most sensitive answers).
    BirthRecord = apps.get_model("delivery", "BirthRecord")
    Newborn = apps.get_model("delivery", "Newborn")
    births = [
        {
            **pick(
                b,
                (
                    "delivered_at",
                    "place",
                    "facility_name",
                    "mode",
                    "estimated_blood_loss_ml",
                    "complications",
                    "complications_other",
                    "attended_by",
                    "notes",
                ),
            ),
            "pregnancy_id": str(b.pregnancy_id),
            "by": _name(b.recorded_by),
            "newborns": [
                pick(
                    n,
                    (
                        "order",
                        "outcome",
                        "sex",
                        "birth_weight_g",
                        "apgar_1",
                        "apgar_5",
                        "resuscitated",
                        "breastfed_within_1h",
                        "birth_doses",
                    ),
                )
                for n in Newborn.objects.filter(birth_record=b).order_by("order")
            ],
        }
        for b in BirthRecord.objects.filter(pregnancy_id__in=pregnancy_ids).select_related("recorded_by")
    ]

    data = {
        "patient": identity(patient),
        "pregnancies": _pregnancies(pregnancies),
        "risk_summary": _risk_summary(assessments),
        "alerts": alerts,
        "care_plans": care_plans,
        "documents": documents,
        "lab_results": lab_results,
        "lab_reviews": lab_reviews,
        "symptom_reports": symptoms,
        "medication_schedules": medicines,
        "instructions": instructions,
        "appointments": appointments,
        "monitoring_notes": notes,
        "data_bounds": bounds,
        "consents": consents,
        "emergency_contacts": contacts,
        "clinical_visits": visits,
        "births": births,
        "transfer": {
            "id": str(transfer.id),
            "to_hospital": transfer.to_organization_name,
            "reason": transfer.reason,
            "note": transfer.note,
            "requested_by": transfer.requested_by_name,
            "requested_at": plain(transfer.requested_at),
        },
    }

    readings = list(VitalReading.objects.filter(pregnancy_id__in=pregnancy_ids).order_by("recorded_at"))
    snapshot = TransferredPatientSnapshot.objects.create(
        organization_id=transfer.from_organization_id,
        transfer=transfer,
        from_location_id=patient.location_id,
        patient_ref=patient.id,
        patient_name=patient.full_name,
        transferred_to_name=transfer.to_organization_name,
        transferred_at=at,
        data=data,
        reading_count=len(readings),
    )
    items = []
    for reading in readings:
        assessment = by_reading.get(reading.id)
        items.append(
            TransferSnapshotItem(
                snapshot=snapshot,
                organization_id=transfer.from_organization_id,
                kind=TransferSnapshotItem.KIND_READING,
                occurred_at=reading.recorded_at,
                data={
                    **pick(reading, READING_FIELDS),
                    "pregnancy_id": str(reading.pregnancy_id),
                    "risk": pick(assessment, ASSESSMENT_FIELDS) if assessment else None,
                },
            )
        )
    TransferSnapshotItem.objects.bulk_create(items, batch_size=1000)
    return snapshot
