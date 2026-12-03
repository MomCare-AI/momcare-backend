"""Antenatal visit payloads (Phase 16, design C2).

Input is strict: unknown keys are refused (a misspelt field must not vanish
silently into a clinical record). Visit vitals are validated by the reading
endpoint's own serializer (``VitalReadingCreateSerializer``), never a copy.
"""

from __future__ import annotations

from django.utils import timezone
from rest_framework import serializers

from momcare_platform.core.common.obstetrics import calculate_gestational_age
from momcare_platform.core.common.people import related_or_none
from momcare_platform.core.common.validators import (
    BODY_MEASURE_LIMITS,
    body_measure_message,
    validate_recorded_at,
)
from momcare_platform.modules.pregnancy.visits import schedule
from momcare_platform.modules.pregnancy.visits.flags import visit_flags
from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit
from momcare_platform.modules.pregnancy.visits.services import EDITABLE_FIELDS, visit_day
from momcare_platform.modules.pregnancy.vitals.api.serializers import VitalReadingSerializer

# What a visit may carry as vitals (design C2): the reading endpoint's own
# fields, minus age and the band's 0-10 scores, which are not taken at a visit.
VISIT_VITAL_FIELDS = (
    "systolic_bp",
    "diastolic_bp",
    "heart_rate",
    "body_temp_f",
    "spo2",
    "respiratory_rate",
    "hemoglobin",
    "blood_glucose",
    "glucose_context",
)
NOTES_MAX = 2000


def _measure(field: str, *, integer: bool = False):
    low, high, _unit, _label = BODY_MEASURE_LIMITS[field]
    message = body_measure_message(field)
    if integer:
        return serializers.IntegerField(
            required=False,
            allow_null=True,
            min_value=int(low),
            max_value=int(high),
            error_messages={"min_value": message, "max_value": message},
        )
    return serializers.DecimalField(
        max_digits=4,
        decimal_places=1,
        required=False,
        allow_null=True,
        min_value=low,
        max_value=high,
        error_messages={"min_value": message, "max_value": message},
    )


class StrictSerializer(serializers.Serializer):
    def validate(self, attrs):
        unknown = sorted(set(self.initial_data) - set(self.fields)) if hasattr(self.initial_data, "keys") else []
        if unknown:
            raise serializers.ValidationError({key: ["Unknown field."] for key in unknown})
        return attrs


class VisitFieldsSerializer(StrictSerializer):
    """The visit's own measurements (shared by create and correct)."""

    contact_number = serializers.IntegerField(required=False, allow_null=True, min_value=1, max_value=8)
    weight_kg = _measure("weight_kg")
    fundal_height_cm = _measure("fundal_height_cm")
    fetal_heart_rate_bpm = _measure("fetal_heart_rate_bpm", integer=True)
    fetal_heart_not_heard = serializers.BooleanField(required=False)
    fetal_movements = serializers.ChoiceField(choices=ClinicalVisit.MOVEMENT_CHOICES, required=False)
    presentation = serializers.ChoiceField(
        choices=ClinicalVisit.PRESENTATION_CHOICES, required=False, allow_blank=True
    )
    oedema = serializers.ChoiceField(choices=ClinicalVisit.OEDEMA_CHOICES, required=False, allow_blank=True)
    urine_protein = serializers.ChoiceField(choices=ClinicalVisit.DIPSTICK_CHOICES, required=False)
    urine_glucose = serializers.ChoiceField(choices=ClinicalVisit.DIPSTICK_CHOICES, required=False)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=NOTES_MAX)
    # Phase 17 (design C1): the WHO contact checklist, keyed by the codes in
    # ``schedule.CHECKLIST``; each value one of ``schedule.CHECKLIST_VALUES``.
    checklist = serializers.DictField(required=False, allow_empty=True)

    def validate_checklist(self, value):
        unknown = sorted(set(value) - set(schedule.CHECKLIST_BY_CODE))
        if unknown:
            raise serializers.ValidationError(
                f"Not a checklist item: {', '.join(unknown)}. Items: {', '.join(schedule.CHECKLIST_BY_CODE)}."
            )
        bad = sorted(code for code, answer in value.items() if answer not in schedule.CHECKLIST_VALUES)
        if bad:
            raise serializers.ValidationError(
                f"Answer each item with one of {', '.join(schedule.CHECKLIST_VALUES)} (check: {', '.join(bad)})."
            )
        return dict(value)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = self.context.get("instance")
        fhr = attrs.get("fetal_heart_rate_bpm", getattr(instance, "fetal_heart_rate_bpm", None))
        not_heard = attrs.get("fetal_heart_not_heard", getattr(instance, "fetal_heart_not_heard", False))
        if fhr is not None and not_heard:
            raise serializers.ValidationError(
                {"fetal_heart_not_heard": ["A fetal heart rate was given; it cannot also be 'not heard'."]}
            )
        presentation = attrs.get("presentation")
        if presentation and presentation != "unknown":
            pregnancy = self.context.get("pregnancy")
            visited_at = attrs.get("visited_at") or getattr(instance, "visited_at", None) or timezone.now()
            age = (
                calculate_gestational_age(pregnancy.edd, visit_day(visited_at))
                if pregnancy is not None and pregnancy.edd
                else None
            )
            if age is not None and age.weeks < ClinicalVisit.PRESENTATION_FROM_WEEK:
                raise serializers.ValidationError(
                    {
                        "presentation": [
                            f"Presentation is recorded from {ClinicalVisit.PRESENTATION_FROM_WEEK} weeks "
                            f"(this visit is at {age.weeks} weeks)."
                        ]
                    }
                )
        return attrs


class VisitCreateSerializer(VisitFieldsSerializer):
    visited_at = serializers.DateTimeField(required=False, validators=[validate_recorded_at])
    appointment = serializers.UUIDField(required=False, allow_null=True)
    vitals = serializers.DictField(required=False, allow_empty=True)
    kind = serializers.ChoiceField(choices=ClinicalVisit.KIND_CHOICES, required=False)

    def validate_vitals(self, value):
        unknown = sorted(set(value) - set(VISIT_VITAL_FIELDS))
        if unknown:
            raise serializers.ValidationError(
                f"Not a visit vital: {', '.join(unknown)}. Allowed: {', '.join(VISIT_VITAL_FIELDS)}."
            )
        return value


class VisitUpdateSerializer(VisitFieldsSerializer):
    def validate(self, attrs):
        locked = sorted(set(self.initial_data) & {"visited_at", "appointment", "vitals", "kind"})
        if locked:
            raise serializers.ValidationError(
                {
                    key: [
                        "Cannot be changed after the visit is saved. A wrong reading is corrected by a new "
                        "reading; a wrong date by a new visit."
                    ]
                    for key in locked
                }
            )
        attrs = super().validate(attrs)
        if not attrs:
            raise serializers.ValidationError("Send at least one field to change.")
        return attrs


def _person(user) -> dict | None:
    if user is None:
        return None
    return {"id": str(user.pk), "name": user.get_full_name() or user.email}


def gestational_age_at(visit) -> dict:
    age = calculate_gestational_age(visit.pregnancy.edd, visit_day(visit.visited_at)) if visit.pregnancy.edd else None
    return {"weeks": age.weeks, "days": age.days, "display": str(age)} if age else {"weeks": None, "days": None}


def visit_payload(visit: ClinicalVisit, *, reading=None, risk: dict | None = None) -> dict:
    """The staff view of one visit. ``reading`` is the linked reading (looked
    up by the caller, in its tenant); ``risk`` the reading's risk block when
    the visit was just recorded."""
    reading_body = None
    if reading is not None:
        reading_body = dict(VitalReadingSerializer(reading).data)
        if risk is not None:
            reading_body.update(risk)
    location = related_or_none(visit, "location")
    return {
        "id": str(visit.pk),
        "kind": visit.kind,
        "patient_id": str(visit.patient_id),
        "pregnancy_id": str(visit.pregnancy_id),
        "visited_at": visit.visited_at,
        "gestational_age": gestational_age_at(visit),
        "contact_number": visit.contact_number,
        "location": {"id": str(location.pk), "name": location.name} if location else None,
        "appointment_id": str(visit.appointment_id) if visit.appointment_id else None,
        "reading_id": str(visit.reading_id) if visit.reading_id else None,
        "reading": reading_body,
        **{field: getattr(visit, field) for field in EDITABLE_FIELDS if field != "contact_number"},
        "weight_kg": None if visit.weight_kg is None else f"{visit.weight_kg:f}",
        "fundal_height_cm": None if visit.fundal_height_cm is None else f"{visit.fundal_height_cm:f}",
        "checklist": visit.checklist or {},
        "flags": visit_flags(visit, reading),
        "recorded_by": _person(related_or_none(visit, "recorded_by")),
        "updated_by": _person(related_or_none(visit, "updated_by")),
        "created_at": visit.created_at,
        "updated_at": visit.updated_at,
        "editable_until": visit.editable_until,
        "is_editable": visit.is_editable,
    }


def my_visit_payload(visit: ClinicalVisit, *, reading=None) -> dict:
    """Her app's view: when, where, her weight and blood pressure. Never the
    clinician's notes, flags, dipstick or fetal findings (those are for the
    conversation at the visit, not a list on her phone)."""
    location = related_or_none(visit, "location")
    bp = None
    if reading is not None and reading.systolic_bp is not None and reading.diastolic_bp is not None:
        bp = {"systolic": int(reading.systolic_bp), "diastolic": int(reading.diastolic_bp)}
    return {
        "id": str(visit.pk),
        "kind": visit.kind,
        "visited_at": visit.visited_at,
        "place": location.name if location else None,
        "contact_number": visit.contact_number,
        "weight_kg": None if visit.weight_kg is None else f"{visit.weight_kg:f}",
        "blood_pressure": bp,
    }
