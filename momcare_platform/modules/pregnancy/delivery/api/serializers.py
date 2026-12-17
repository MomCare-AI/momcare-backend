"""Birth record, newborn and discharge payloads (Phase 18, design C3).

Input is strict: unknown keys are refused (a misspelt field must not vanish
silently into a clinical record).
"""

from __future__ import annotations

from rest_framework import serializers

from momcare_platform.core.common.obstetrics import (
    birth_weight_category,
    gestational_age_at_birth,
    is_term,
    postnatal_day,
)
from momcare_platform.core.common.people import related_or_none
from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.common.validators import (
    BODY_MEASURE_LIMITS,
    body_measure_message,
    validate_recorded_at,
)
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.delivery import catalogue, pnc_schedule
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord, Newborn
from momcare_platform.modules.pregnancy.delivery.services import birth_flags
from momcare_platform.modules.pregnancy.shared import local_today
from momcare_platform.modules.pregnancy.visits.api.serializers import StrictSerializer

NOTES_MAX = 2000


def _limited_int(field: str, **kwargs):
    low, high, _unit, _label = BODY_MEASURE_LIMITS[field]
    message = body_measure_message(field)
    return serializers.IntegerField(
        min_value=int(low), max_value=int(high), error_messages={"min_value": message, "max_value": message}, **kwargs
    )


class StrictNestedSerializer(serializers.Serializer):
    """Unknown keys refused inside a nested list too (a nested serializer has
    no ``initial_data`` of its own, so ``StrictSerializer``'s check cannot run)."""

    def to_internal_value(self, data):
        if hasattr(data, "keys"):
            unknown = sorted(set(data) - set(self.fields))
            if unknown:
                raise serializers.ValidationError({key: ["Unknown field."] for key in unknown})
        return super().to_internal_value(data)


class NewbornInputSerializer(StrictNestedSerializer):
    order = serializers.IntegerField(min_value=1, max_value=catalogue.MAX_NEWBORNS, required=False, default=1)
    outcome = serializers.ChoiceField(choices=catalogue.OUTCOME_CHOICES)
    sex = serializers.ChoiceField(choices=catalogue.SEX_CHOICES, required=False, allow_blank=True)
    birth_weight_g = _limited_int("birth_weight_g", required=False, allow_null=True)
    apgar_1 = serializers.IntegerField(min_value=0, max_value=10, required=False, allow_null=True)
    apgar_5 = serializers.IntegerField(min_value=0, max_value=10, required=False, allow_null=True)
    resuscitated = serializers.ChoiceField(choices=catalogue.TRI_STATE, required=False)
    breastfed_within_1h = serializers.ChoiceField(choices=catalogue.TRI_STATE, required=False, allow_blank=True)
    birth_doses = serializers.DictField(required=False, allow_empty=True)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=NOTES_MAX)

    def validate_birth_doses(self, value):
        unknown = sorted(set(value) - set(catalogue.BIRTH_DOSES))
        if unknown:
            raise serializers.ValidationError(
                f"Not a birth dose: {', '.join(unknown)}. Doses: {', '.join(catalogue.BIRTH_DOSES)}."
            )
        bad = sorted(code for code, answer in value.items() if answer not in catalogue.DOSE_ANSWERS)
        if bad:
            raise serializers.ValidationError(
                f"Answer each dose with one of {', '.join(catalogue.DOSE_ANSWERS)} (check: {', '.join(bad)})."
            )
        return dict(value)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if attrs["outcome"] not in catalogue.BORN_ALIVE_OUTCOMES:
            given = sorted(k for k in ("breastfed_within_1h", "birth_doses") if attrs.get(k))
            if given:
                raise serializers.ValidationError({k: ["Recorded only for a baby born alive."] for k in given})
        return attrs


class BirthRecordInputSerializer(StrictSerializer):
    delivered_at = serializers.DateTimeField(validators=[validate_recorded_at])
    place = serializers.ChoiceField(choices=catalogue.PLACE_CHOICES)
    facility_name = serializers.CharField(required=False, allow_blank=True, max_length=200)
    mode = serializers.ChoiceField(choices=catalogue.MODE_CHOICES)
    estimated_blood_loss_ml = _limited_int("estimated_blood_loss_ml", required=False, allow_null=True)
    complications = serializers.ListField(
        child=serializers.ChoiceField(choices=catalogue.COMPLICATION_CHOICES), required=False, max_length=10
    )
    complications_other = serializers.CharField(required=False, allow_blank=True, max_length=255)
    attended_by = serializers.ChoiceField(choices=catalogue.ATTENDED_BY_CHOICES, required=False)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=NOTES_MAX)
    newborns = NewbornInputSerializer(many=True, allow_empty=False)

    def validate_complications(self, value):
        return list(dict.fromkeys(value))

    def validate_newborns(self, value):
        orders = [item.get("order", 1) for item in value]
        if len(set(orders)) != len(orders):
            raise serializers.ValidationError("Each baby needs its own order (1 for the first born, 2, ...).")
        if len(value) > catalogue.MAX_NEWBORNS:
            raise serializers.ValidationError(f"At most {catalogue.MAX_NEWBORNS} babies.")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        errors = {}
        if "other" in (attrs.get("complications") or []) and not (attrs.get("complications_other") or "").strip():
            errors["complications_other"] = ["Describe the other complication."]
        if attrs.get("facility_name") and attrs.get("place") != "other_facility":
            errors["facility_name"] = ["Name a facility only when she gave birth at another facility."]
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class DischargeSerializer(StrictSerializer):
    status = serializers.ChoiceField(
        choices=[c for c in Pregnancy.STATUS_CHOICES if c[0] != Pregnancy.STATUS_ACTIVE],
        required=False,
        help_text="How the pregnancy ended. Default: delivered when a birth is recorded.",
    )
    reason = serializers.ChoiceField(
        choices=[c for c in Pregnancy.DISCHARGE_REASON_CHOICES if c[0] != Pregnancy.DISCHARGE_OUTCOME_RECORDED]
    )
    outcome_date = serializers.DateField(required=False, allow_null=True)
    follow_up = serializers.CharField(required=False, allow_blank=True, max_length=NOTES_MAX)


# ── Out ──────────────────────────────────────────────────────────────────────


def _person(user) -> dict | None:
    return None if user is None else {"id": str(user.pk), "name": user.get_full_name() or user.email}


def newborn_payload(baby: Newborn, record: BirthRecord, pregnancy) -> dict:
    age = gestational_age_at_birth(pregnancy.edd, record.delivered_on)
    return {
        "id": str(baby.pk),
        "order": baby.order,
        "outcome": baby.outcome,
        "outcome_display": baby.get_outcome_display(),
        "sex": baby.sex,
        "birth_weight_g": baby.birth_weight_g,
        "apgar_1": baby.apgar_1,
        "apgar_5": baby.apgar_5,
        "resuscitated": baby.resuscitated,
        "breastfed_within_1h": baby.breastfed_within_1h or None,
        "birth_doses": baby.birth_doses or {},
        "notes": baby.notes,
        # Derived on read: WHO low birth weight (< 2500 g) and preterm (< 37 weeks).
        "birth_weight_category": birth_weight_category(baby.birth_weight_g),
        "preterm": None if age is None else not is_term(age),
    }


def birth_record_payload(record: BirthRecord, pregnancy, newborns) -> dict:
    age = gestational_age_at_birth(pregnancy.edd, record.delivered_on)
    return {
        "id": str(record.pk),
        "pregnancy_id": str(record.pregnancy_id),
        "patient_id": str(record.patient_id),
        "delivered_at": record.delivered_at,
        "gestational_age_at_birth": (
            {"weeks": age.weeks, "days": age.days, "display": str(age)} if age else {"weeks": None, "days": None}
        ),
        "postnatal_day": postnatal_day(record.delivered_on, local_today(pregnancy)),
        "place": record.place,
        "facility_name": record.facility_name,
        "mode": record.mode,
        "mode_display": record.get_mode_display(),
        "estimated_blood_loss_ml": record.estimated_blood_loss_ml,
        "complications": record.complications or [],
        "complications_other": record.complications_other,
        "attended_by": record.attended_by,
        "notes": record.notes,
        "newborns": [newborn_payload(baby, record, pregnancy) for baby in newborns],
        "flags": birth_flags(record),
        "recorded_by": _person(related_or_none(record, "recorded_by")),
        "updated_by": _person(related_or_none(record, "updated_by")),
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "editable_until": record.editable_until,
        "is_editable": record.is_editable,
        "sources": {k: catalogue.SOURCES[k] for k in ("WHO-PPH12", "WHO-LBW", "WHO-NB17", "PK-EPI")},
        "clinical_review": "Not reviewed by an obstetrician or a paediatrician.",
    }


def staff_pnc_contact(row: dict) -> dict:
    return {
        **{k: v for k, v in row.items() if k != "visits"},
        "visits": [
            {
                "id": str(v.pk),
                "visited_at": v.visited_at,
                "fp_counselling_done": v.fp_counselling_done,
                "fp_method_chosen": v.fp_method_chosen or None,
            }
            for v in row["visits"]
        ],
    }


def my_birth_payload(record: BirthRecord, pregnancy, newborns, rows) -> dict:
    """Her app: the date, how her baby was born, each baby's weight, her
    postnatal check-ups. No clinician's notes, scores or complications."""
    return {
        "delivered_at": record.delivered_at,
        "postnatal_day": postnatal_day(record.delivered_on, local_today(pregnancy)),
        "mode": record.mode,
        "mode_display": record.get_mode_display(),
        "babies": [
            {
                "order": baby.order,
                "sex": baby.sex or None,
                "birth_weight_g": baby.birth_weight_g,
                "outcome": baby.outcome,
            }
            for baby in newborns
        ],
        "pnc_schedule": [pnc_schedule.her_contact(row) for row in rows],
        "next_check_up": (
            pnc_schedule.her_next_contact(rows, resolve_location_tz(pregnancy.patient.location))
            if pregnancy.is_active
            else None
        ),
    }
