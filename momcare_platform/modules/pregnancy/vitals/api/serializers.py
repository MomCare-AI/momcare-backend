from rest_framework import serializers

from momcare_platform.core.common.validators import (
    VITAL_LIMITS,
    ValidatedFieldsMixin,
    validate_recorded_at,
    vital_range_message,
)
from momcare_platform.modules.pregnancy.vitals.models import Device, RiskAssessment, VitalReading

# The 9 vitals the risk model trains and predicts on — every reading-carrying
# field on VitalReading, kept as one list so the create serializer and the
# view stay in sync with the model without repeating the field names twice.
VITAL_FIELDS = [
    "age",
    "systolic_bp",
    "diastolic_bp",
    "heart_rate",
    "body_temp_f",
    "hemoglobin",
    "blood_glucose",
    "stress_score",
    "phys_activity_score",
]

# Physiologically-plausible bounds, not alarm levels -- one table for the whole
# platform, in core/common/validators.py (VITAL_LIMITS), served to clients by
# GET /api/meta/validation-rules/. See its comment for why that table and not
# the older, slightly different one that used to live here.
VITAL_BOUNDS = {field: (low, high) for field, (low, high, _unit, _label) in VITAL_LIMITS.items()}


def _bounded(field: str, *, integer: bool = False):
    low, high = VITAL_BOUNDS[field]
    message = vital_range_message(field)
    if integer:
        return serializers.IntegerField(
            required=False,
            allow_null=True,
            min_value=int(low),
            max_value=int(high),
            error_messages={"min_value": message, "max_value": message},
        )
    return serializers.DecimalField(
        max_digits=6,
        decimal_places=2,
        required=False,
        allow_null=True,
        min_value=low,
        max_value=high,
        error_messages={"min_value": message, "max_value": message},
    )


class VitalReadingSerializer(serializers.ModelSerializer):
    source_display = serializers.CharField(source="get_source_display", read_only=True)

    class Meta:
        model = VitalReading
        fields = [
            "id",
            *VITAL_FIELDS,
            "source",
            "source_display",
            "recorded_at",
            "device",
        ]
        read_only_fields = fields


class PatientVitalReadingSerializer(VitalReadingSerializer):
    """A reading as its owner sees it: the values and when, without the internal device id."""

    class Meta(VitalReadingSerializer.Meta):
        fields = [f for f in VitalReadingSerializer.Meta.fields if f != "device"]
        read_only_fields = fields


class VitalReadingCreateSerializer(serializers.Serializer):
    """One reading event, from a device or entered by staff.

    Every vital is optional — a reading event does not have to carry all 9
    every time (hemoglobin in particular usually will not, since it comes
    from a monthly lab report, not the band). At least one must be present,
    or there is nothing to record.

    ``pregnancy`` is never accepted here — it comes from the URL and is scoped
    to the caller's hospital, so a reading cannot be filed against someone
    else's patient.

    Each vital is bounded to a physiologically-plausible range (see
    ``VITAL_BOUNDS``) — wide enough that a genuine extreme emergency reading
    is always accepted, tight enough to reject a data-entry mistake (a heart
    rate of "1000") at the door rather than discovering it later and needing
    to rescore.
    """

    age = _bounded("age", integer=True)
    systolic_bp = _bounded("systolic_bp")
    diastolic_bp = _bounded("diastolic_bp")
    heart_rate = _bounded("heart_rate")
    body_temp_f = _bounded("body_temp_f")
    hemoglobin = _bounded("hemoglobin")
    blood_glucose = _bounded("blood_glucose")
    stress_score = _bounded("stress_score")
    phys_activity_score = _bounded("phys_activity_score")
    # Always required, never inferred — see VitalReading's own docstring on
    # why a device being assigned does not mean these particular numbers
    # came from it.
    source = serializers.ChoiceField(choices=VitalReading.SOURCE_CHOICES)
    recorded_at = serializers.DateTimeField(required=False, validators=[validate_recorded_at])

    def validate(self, attrs):
        # Both halves or neither: a systolic with no diastolic is not a blood
        # pressure, and a rule evaluating 140/? cannot decide.
        systolic = attrs.get("systolic_bp")
        diastolic = attrs.get("diastolic_bp")
        if (systolic is None) != (diastolic is None):
            raise serializers.ValidationError(
                {"diastolic_bp": "Blood pressure needs both systolic and diastolic values."},
            )
        if systolic is not None and systolic <= diastolic:
            raise serializers.ValidationError(
                {"systolic_bp": "Systolic pressure must be higher than diastolic."},
            )

        if not any(attrs.get(field) is not None for field in VITAL_FIELDS):
            raise serializers.ValidationError("At least one vital must be provided.")

        return attrs


class DeviceSerializer(ValidatedFieldsMixin, serializers.ModelSerializer):
    field_rules = {"serial_number": "registration_number"}

    status_display = serializers.CharField(source="get_status_display", read_only=True)
    acquisition_display = serializers.CharField(source="get_acquisition_display", read_only=True)
    wearer_name = serializers.CharField(
        source="assigned_pregnancy.patient.full_name",
        read_only=True,
        default="",
    )
    is_assigned = serializers.BooleanField(read_only=True)

    class Meta:
        model = Device
        fields = [
            "id",
            "serial_number",
            "status",
            "status_display",
            "acquisition",
            "acquisition_display",
            "assigned_pregnancy",
            "wearer_name",
            "is_assigned",
            "assigned_at",
            "notes",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "status_display",
            "acquisition_display",
            "assigned_pregnancy",
            "wearer_name",
            "is_assigned",
            "assigned_at",
            "created_at",
        ]


class RiskAssessmentSerializer(serializers.ModelSerializer):
    risk_level_display = serializers.CharField(source="get_risk_level_display", read_only=True)
    final_risk_level_display = serializers.CharField(source="get_final_risk_level_display", read_only=True)
    review_status_display = serializers.CharField(source="get_review_status_display", read_only=True)
    needs_review = serializers.BooleanField(read_only=True)
    verified_by_name = serializers.CharField(
        source="verified_by.get_full_name",
        read_only=True,
        default="",
    )
    # The vitals behind this judgement, inline — a caller reading an
    # assessment gets the reading with it, not just a reading_id it has to
    # look up separately.
    reading = VitalReadingSerializer(read_only=True)

    class Meta:
        model = RiskAssessment
        fields = [
            "id",
            "risk_level",
            "risk_level_display",
            "final_risk_level",
            "final_risk_level_display",
            "previous_risk_level",
            "confirmed_risk_level",
            "review_status",
            "review_status_display",
            "flagged_for_review",
            "reading",
            "bp_category",
            "heart_rate_category",
            "temperature_category",
            "glucose_category",
            "hemoglobin_category",
            "confidence",
            "assessed_at",
            "needs_review",
            "verified_at",
            "verified_by_name",
        ]
        read_only_fields = fields


class PatientRiskAssessmentSerializer(serializers.ModelSerializer):
    """A risk assessment as its owner sees it: the level that was acted on, the category of each
    vital, when, and the reading behind it. Nothing of the staff review workflow -- the model's raw
    answer, its confidence, whether it was flagged, review status, who confirmed it."""

    final_risk_level_display = serializers.CharField(source="get_final_risk_level_display", read_only=True)
    reading = PatientVitalReadingSerializer(read_only=True)

    class Meta:
        model = RiskAssessment
        fields = [
            "id",
            "final_risk_level",
            "final_risk_level_display",
            "bp_category",
            "heart_rate_category",
            "temperature_category",
            "glucose_category",
            "hemoglobin_category",
            "assessed_at",
            "reading",
        ]
        read_only_fields = fields


class DeviceAssignSerializer(serializers.Serializer):
    device_id = serializers.UUIDField()
    acquisition = serializers.ChoiceField(
        choices=Device.ACQUISITION_CHOICES,
        required=False,
        allow_blank=True,
        default="",
    )
