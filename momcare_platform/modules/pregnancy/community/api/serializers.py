"""Input serializers for NGO field work (Phase 21).

Outputs are built field by field in ``services.py`` / ``referrals.py`` (the
NGO payload pattern of Phase 10A), never with a ModelSerializer, so a new model
field can never leak into an NGO or hospital response by default.
"""

from __future__ import annotations

import re
from datetime import date

from django.utils import timezone
from rest_framework import serializers

from momcare_platform.core.common import sync
from momcare_platform.core.common.countries import is_country_code
from momcare_platform.core.common.validators import (
    VITAL_LIMITS,
    ValidatedFieldsMixin,
    validate_date_of_birth,
    vital_range_message,
)
from momcare_platform.core.ngo.api.serializers import resolve_area
from momcare_platform.modules.pregnancy.community.models import (
    CHECKLIST_PHASE_CHOICES,
    CONSENT_STATUS_CHOICES,
    GRANTED,
    PURPOSE_CHOICES,
    URGENCY_CHOICES,
    VISIT_PHASE_CHOICES,
    WORKER_METHODS,
    HomeVisit,
)
from momcare_platform.modules.pregnancy.community.referrals import CANCEL_REASONS, OUTCOME_REASONS
from momcare_platform.modules.pregnancy.emergencies.api.serializers import CoordinateField

# A self-reported month of birth: up to 3 months past (she may be met just
# after the birth) and at most 10 months ahead (a pregnancy is ~9 months).
# Plausibility, not dating. Builder's call.
EXPECTED_MONTH_PAST = 3
EXPECTED_MONTH_AHEAD = 10


def client_time(value):
    problem = sync.check_client_time(value)
    if problem:
        raise serializers.ValidationError(problem)
    return value


def _month_index(day: date) -> int:
    return day.year * 12 + day.month - 1


def parse_month(value) -> date:
    text = str(value or "").strip()
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{1,2}", text):  # ASCII digits; a 12-digit year overflowed date()
            raise ValueError(text)
        year, month = (int(part) for part in text.split("-"))
        parsed = date(year, month, 1)
    except ValueError, TypeError:
        raise serializers.ValidationError("Enter the month as YYYY-MM.") from None
    now = _month_index(timezone.localdate())
    if not -EXPECTED_MONTH_PAST <= _month_index(parsed) - now <= EXPECTED_MONTH_AHEAD:
        raise serializers.ValidationError(
            f"Expected month must be within {EXPECTED_MONTH_PAST} months back and {EXPECTED_MONTH_AHEAD} ahead."
        )
    return parsed


class MonthField(serializers.Field):
    def to_internal_value(self, data):
        return parse_month(data)

    def to_representation(self, value):
        return value.strftime("%Y-%m") if value else None


def _vital(name: str, *, decimal: bool = False):
    low, high = VITAL_LIMITS[name][0], VITAL_LIMITS[name][1]
    common = {
        "required": False,
        "allow_null": True,
        "error_messages": {
            "min_value": vital_range_message(name).replace("%%", "%"),
            "max_value": vital_range_message(name).replace("%%", "%"),
        },
    }
    if decimal:
        return serializers.DecimalField(max_digits=5, decimal_places=1, min_value=low, max_value=high, **common)
    return serializers.IntegerField(min_value=int(low), max_value=int(high), **common)


class ConsentBlockSerializer(serializers.Serializer):
    """Her consent as the worker records it (verbal, signed or thumbprint)."""

    status = serializers.ChoiceField(choices=CONSENT_STATUS_CHOICES, required=False, default=GRANTED)
    method = serializers.ChoiceField(choices=WORKER_METHODS)
    text_version = serializers.CharField(max_length=32)
    recorded_at = serializers.DateTimeField(required=False, validators=[client_time])
    # Member registration only: she also agreed to the NGO keeping her home's location.
    home_location = serializers.BooleanField(required=False, default=False)
    home_location_text_version = serializers.CharField(max_length=32, required=False)


class MemberFieldsSerializer(ValidatedFieldsMixin, serializers.Serializer):
    """Her details as the NGO keeps them. ``partial=True`` for an edit."""

    # A village is often numbered ("Chak 12 GB"): the address-line rule, not the
    # city rule (which refuses digits).
    field_rules = {"name": "person_name", "phone": "phone", "village": "address_line"}

    name = serializers.CharField(max_length=60)
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True)
    country_code = serializers.CharField(max_length=2, required=False)
    admin1 = serializers.IntegerField(required=False, allow_null=True)
    admin2 = serializers.IntegerField(required=False, allow_null=True)
    village = serializers.CharField(max_length=80, required=False, allow_blank=True)
    age_years = serializers.IntegerField(
        required=False, allow_null=True, min_value=int(VITAL_LIMITS["age"][0]), max_value=int(VITAL_LIMITS["age"][1])
    )
    date_of_birth = serializers.DateField(required=False, allow_null=True, validators=[validate_date_of_birth])
    expected_delivery_month = MonthField(required=False, allow_null=True)
    home_latitude = serializers.DecimalField(
        max_digits=9, decimal_places=6, min_value=-90, max_value=90, required=False, allow_null=True
    )
    home_longitude = serializers.DecimalField(
        max_digits=9, decimal_places=6, min_value=-180, max_value=180, required=False, allow_null=True
    )

    def validate(self, attrs):
        default_country = self.context.get("default_country") or "PK"
        if "country_code" in attrs or "admin1" in attrs or "admin2" in attrs:
            code = (attrs.get("country_code") or default_country).upper()
            if not is_country_code(code):
                raise serializers.ValidationError(
                    {"country_code": "Unknown country code. Use an ISO code such as PK."}
                )
            attrs["country_code"] = code
            if attrs.get("admin1"):
                attrs["admin1"], attrs["admin2"] = resolve_area(code, attrs["admin1"], attrs.get("admin2"))
            elif attrs.get("admin2"):
                raise serializers.ValidationError({"admin2": "Choose the province / state first."})
            else:
                attrs["admin1"], attrs["admin2"] = None, None
        if "phone" in attrs:
            attrs["phone"] = (attrs["phone"] or "").strip()
        if "village" in attrs:
            attrs["village"] = (attrs["village"] or "").strip()
        return attrs


class MemberCreateSerializer(MemberFieldsSerializer):
    consent = ConsentBlockSerializer()


class MemberUpdateSerializer(MemberFieldsSerializer):
    """An edit names the copy it was made on (``base_updated_at``, design X7)."""

    base_updated_at = serializers.DateTimeField()


class AssignSerializer(serializers.Serializer):
    worker = serializers.UUIDField(allow_null=True)


class ConsentChangeSerializer(serializers.Serializer):
    purpose = serializers.ChoiceField(choices=PURPOSE_CHOICES)
    status = serializers.ChoiceField(choices=CONSENT_STATUS_CHOICES)
    method = serializers.ChoiceField(choices=WORKER_METHODS)
    text_version = serializers.CharField(max_length=32)
    recorded_at = serializers.DateTimeField(required=False, validators=[client_time])


class HerConsentSerializer(serializers.Serializer):
    """Her own answer, in her app (method ``app``)."""

    purpose = serializers.ChoiceField(choices=PURPOSE_CHOICES)
    status = serializers.ChoiceField(choices=CONSENT_STATUS_CHOICES)
    text_version = serializers.CharField(max_length=32)


class LinkCodeSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=6, min_length=6)


class ChecklistSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    description = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    phase = serializers.ChoiceField(choices=CHECKLIST_PHASE_CHOICES, required=False, default="any")
    items = serializers.ListField(child=serializers.DictField(), allow_empty=False)


class ChecklistUpdateSerializer(serializers.Serializer):
    description = serializers.CharField(max_length=500, required=False, allow_blank=True)
    phase = serializers.ChoiceField(choices=CHECKLIST_PHASE_CHOICES, required=False)
    items = serializers.ListField(child=serializers.DictField(), allow_empty=False, required=False)


class ScreeningValuesSerializer(serializers.Serializer):
    """The field kit's measurements. Plausibility = ``VITAL_LIMITS`` (the same
    limits as any typed reading); levels come from the safety net later."""

    measured_at = serializers.DateTimeField(required=False, validators=[client_time])
    systolic_bp = _vital("systolic_bp")
    diastolic_bp = _vital("diastolic_bp")
    heart_rate = _vital("heart_rate")
    body_temp_f = _vital("body_temp_f", decimal=True)
    hemoglobin = _vital("hemoglobin", decimal=True)
    blood_glucose = _vital("blood_glucose", decimal=True)
    glucose_context = serializers.ChoiceField(
        choices=["fasting", "random", "post_meal_1h", "post_meal_2h", "unknown"], required=False
    )


class CheckinSerializer(serializers.Serializer):
    method = serializers.ChoiceField(choices=[c for c, _ in HomeVisit.CHECKIN_CHOICES])
    # Phones send 7+ decimals: rounded to the column's 6 (a "max 9 digits"
    # refusal dropped the whole visit, its screening and its referral).
    latitude = CoordinateField(min_value=-90, max_value=90, required=False, allow_null=True)
    longitude = CoordinateField(min_value=-180, max_value=180, required=False, allow_null=True)
    accuracy_m = serializers.IntegerField(min_value=0, max_value=100_000, required=False, allow_null=True)
    captured_at = serializers.DateTimeField(required=False, allow_null=True, validators=[client_time])

    def validate(self, attrs):
        has_point = attrs.get("latitude") is not None and attrs.get("longitude") is not None
        if (attrs.get("latitude") is None) != (attrs.get("longitude") is None):
            raise serializers.ValidationError({"latitude": "Send both coordinates, or neither."})
        if attrs["method"] == HomeVisit.CHECKIN_NONE and has_point:
            raise serializers.ValidationError({"method": "A check-in with coordinates is gps or manual."})
        if attrs["method"] != HomeVisit.CHECKIN_NONE and not has_point:
            raise serializers.ValidationError({"latitude": "A gps or manual check-in needs its coordinates."})
        return attrs


class AcknowledgementSerializer(serializers.Serializer):
    acknowledged = serializers.BooleanField()
    method = serializers.ChoiceField(choices=WORKER_METHODS)
    text_version = serializers.CharField(max_length=32)
    acknowledged_at = serializers.DateTimeField(required=False, validators=[client_time])


class ReferralBlockSerializer(serializers.Serializer):
    to_organization = serializers.UUIDField()
    to_location = serializers.UUIDField(required=False, allow_null=True)
    urgency = serializers.ChoiceField(choices=URGENCY_CHOICES, required=False, default="routine")
    note = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")
    consent = serializers.DictField()


class ReferralCreateSerializer(ReferralBlockSerializer):
    """``POST /api/ngo/referrals/`` (portal) and the ``referral`` sync item."""

    member = serializers.UUIDField()
    danger_signs = serializers.ListField(child=serializers.CharField(max_length=60), required=False, default=list)
    screening = serializers.UUIDField(required=False, allow_null=True)
    phase = serializers.ChoiceField(choices=VISIT_PHASE_CHOICES, required=False, default="antenatal")


class CancelSerializer(serializers.Serializer):
    reason = serializers.ChoiceField(choices=list(CANCEL_REASONS))


class OutcomeSerializer(serializers.Serializer):
    outcome = serializers.ChoiceField(choices=list(OUTCOME_REASONS))
    reason = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")


class FieldItemSerializer(serializers.Serializer):
    """Schema only: one sync item (``type`` + ``client_id`` + the type's fields)."""

    type = serializers.ChoiceField(
        choices=[
            "member",
            "consent",
            "visit",
            "screening",
            "referral",
            "survey_response",
            "camp_screening",
            "distribution",
        ]
    )
    client_id = serializers.UUIDField()


class FieldSyncSerializer(serializers.Serializer):
    items = FieldItemSerializer(many=True)
