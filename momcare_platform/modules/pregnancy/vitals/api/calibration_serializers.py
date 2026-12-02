"""Serializers for the cuff calibration checks and the approved-model list (Phase 15)."""

from __future__ import annotations

from rest_framework import serializers

from momcare_platform.core.common.people import related_or_none
from momcare_platform.core.common.validators import VITAL_LIMITS, ValidatedFieldsMixin, validate_recorded_at
from momcare_platform.modules.pregnancy.vitals.models import (
    DeviceCalibrationCheck,
    DeviceModel,
    DeviceModelValidation,
)


def _limits(name: str) -> dict:
    low, high = VITAL_LIMITS[name][0], VITAL_LIMITS[name][1]
    return {"min_value": int(low), "max_value": int(high)}


class CalibrationCheckCreateSerializer(ValidatedFieldsMixin, serializers.Serializer):
    """What the clinician types at the visit. Reference values use the same
    plausibility limits as any typed reading (``VITAL_LIMITS``)."""

    field_rules = {"reference_device": "label"}

    device = serializers.UUIDField()
    measured_at = serializers.DateTimeField(validators=[validate_recorded_at])
    reference_method = serializers.ChoiceField(
        choices=DeviceCalibrationCheck.METHOD_CHOICES,
        required=False,
        default=DeviceCalibrationCheck.METHOD_AUTOMATED_CUFF,
    )
    reference_device = serializers.CharField(min_length=3, max_length=120)
    reference_systolic = serializers.IntegerField(required=False, allow_null=True, **_limits("systolic_bp"))
    reference_diastolic = serializers.IntegerField(required=False, allow_null=True, **_limits("diastolic_bp"))
    reference_heart_rate = serializers.IntegerField(required=False, allow_null=True, **_limits("heart_rate"))
    notes = serializers.CharField(required=False, allow_blank=True, max_length=1000, default="")

    def validate(self, attrs):
        systolic, diastolic = attrs.get("reference_systolic"), attrs.get("reference_diastolic")
        if (systolic is None) != (diastolic is None):
            raise serializers.ValidationError(
                {"reference_diastolic": "Give systolic and diastolic together (one cuff reading)."}
            )
        if systolic is not None and diastolic is not None and systolic <= diastolic:
            raise serializers.ValidationError({"reference_systolic": "Systolic must be above diastolic."})
        if systolic is None and attrs.get("reference_heart_rate") is None:
            raise serializers.ValidationError(
                {"reference_systolic": "Give the cuff's blood pressure, its pulse, or both."}
            )
        return attrs


class CalibrationCheckSerializer(serializers.ModelSerializer):
    device_serial = serializers.SerializerMethodField()
    device_model_name = serializers.SerializerMethodField()
    patient_name = serializers.SerializerMethodField()
    recorded_by_name = serializers.SerializerMethodField()
    is_voided = serializers.SerializerMethodField()

    class Meta:
        model = DeviceCalibrationCheck
        fields = [
            "id",
            "device",
            "device_serial",
            "device_model",
            "device_model_name",
            "firmware",
            "pregnancy",
            "patient",
            "patient_name",
            "measured_at",
            "reference_method",
            "reference_device",
            "reference_systolic",
            "reference_diastolic",
            "reference_heart_rate",
            "notes",
            "match_status",
            "window_start",
            "band_systolic",
            "band_diastolic",
            "band_heart_rate",
            "band_bp_measured_at",
            "bp_gap_seconds",
            "diff_systolic",
            "diff_diastolic",
            "diff_heart_rate",
            "matched_at",
            "recorded_by_name",
            "created_at",
            "is_voided",
            "voided_at",
            "void_reason",
        ]
        read_only_fields = fields

    # Every related name is read through ``related_or_none``: after a
    # transfer, or once an NGO band went back, the row stays readable while
    # the related one may not be (Phase 11 rule).
    def get_device_serial(self, obj) -> str:
        device = related_or_none(obj, "device")
        return device.serial_number if device else ""

    def get_device_model_name(self, obj) -> str:
        model = related_or_none(obj, "device_model")
        return str(model) if model else ""

    def get_patient_name(self, obj) -> str:
        patient = related_or_none(obj, "patient")
        return patient.full_name if patient else ""

    def get_recorded_by_name(self, obj) -> str:
        user = related_or_none(obj, "recorded_by")
        return user.get_full_name() if user else ""

    def get_is_voided(self, obj) -> bool:
        return obj.voided_at is not None


class VoidSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=5, max_length=500)


class DeviceModelValidationSerializer(serializers.ModelSerializer):
    is_active = serializers.BooleanField(read_only=True)
    validated_by_email = serializers.SerializerMethodField()
    revoked_by_email = serializers.SerializerMethodField()

    class Meta:
        model = DeviceModelValidation
        fields = [
            "id",
            "device_model",
            "firmware_version",
            "evidence_kind",
            "evidence_reference",
            "evidence_summary",
            "vitals_covered",
            "note",
            "is_active",
            "validated_by_email",
            "validated_at",
            "revoked_at",
            "revoked_by_email",
            "revoke_reason",
        ]
        read_only_fields = fields

    def get_validated_by_email(self, obj) -> str:
        user = related_or_none(obj, "validated_by")
        return user.email if user else ""

    def get_revoked_by_email(self, obj) -> str:
        user = related_or_none(obj, "revoked_by")
        return user.email if user else ""


class DeviceModelValidationCreateSerializer(ValidatedFieldsMixin, serializers.Serializer):
    field_rules = {"firmware_version": "version"}

    firmware_version = serializers.CharField(max_length=64)
    evidence_kind = serializers.ChoiceField(choices=DeviceModelValidation.EVIDENCE_CHOICES)
    evidence_reference = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    vitals_covered = serializers.ListField(
        child=serializers.ChoiceField(choices=DeviceModel.VITAL_CHOICES), required=False, default=list
    )
    note = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")

    def validate_vitals_covered(self, value):
        return sorted(set(value))


class RevokeValidationSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=5, max_length=1000)
