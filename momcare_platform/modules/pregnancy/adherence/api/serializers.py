from __future__ import annotations

import re

from rest_framework import serializers

from momcare_platform.modules.pregnancy.adherence.models import MedicationDose, MedicationSchedule

_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MAX_TIMES_PER_DAY = 6


class ScheduleWriteSerializer(serializers.Serializer):
    times = serializers.ListField(
        child=serializers.CharField(max_length=5), min_length=1, max_length=MAX_TIMES_PER_DAY
    )
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False, allow_null=True)

    def validate_times(self, value):
        bad = [t for t in value if not _TIME.match(t)]
        if bad:
            raise serializers.ValidationError(f"Use 24-hour HH:MM times (e.g. 08:00). Not valid: {', '.join(bad)}.")
        if len(set(value)) != len(value):
            raise serializers.ValidationError("Each time may appear once.")
        return value

    def validate(self, attrs):
        start, end = attrs.get("start_date"), attrs.get("end_date")
        if start and end and end < start:
            raise serializers.ValidationError({"end_date": ["Must be on or after the start date."]})
        return attrs


class ScheduleSerializer(serializers.ModelSerializer):
    medication_id = serializers.UUIDField(read_only=True)
    medication = serializers.CharField(source="medication.text", read_only=True)
    pregnancy_id = serializers.UUIDField(read_only=True)

    class Meta:
        model = MedicationSchedule
        fields = [
            "id",
            "medication_id",
            "medication",
            "pregnancy_id",
            "times",
            "start_date",
            "end_date",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ConfirmDoseSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=[MedicationDose.STATUS_TAKEN, MedicationDose.STATUS_SKIPPED])


class ExerciseLogWriteSerializer(serializers.Serializer):
    item_key = serializers.CharField(max_length=80)
    done = serializers.BooleanField(default=True)
    date = serializers.DateField(required=False)
