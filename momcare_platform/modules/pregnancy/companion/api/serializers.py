"""Input checks for her app's companions (Phase 19). Strict: an unknown key is
a 400, so a typo never silently drops what she meant to record."""

from __future__ import annotations

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers

from momcare_platform.core.common import sync
from momcare_platform.core.common.validators import ValidatedFieldsMixin
from momcare_platform.modules.pregnancy.companion import guidance, services
from momcare_platform.modules.pregnancy.companion.models import FetalMovementLog
from momcare_platform.modules.pregnancy.visits.api.serializers import StrictSerializer

NOTE_MAX = 500


def _client_time(value):
    problem = sync.check_client_time(value)
    if problem:
        raise serializers.ValidationError(problem)
    return value


class ZonedDateTimeField(serializers.DateTimeField):
    """A time that must carry its zone, like the contraction timer's. DRF reads
    a time without one as UTC before any validator sees it (review batch 52:
    her local time an hour ago became "in the future" and a reduced-movement
    log was refused, so its alert was never filed)."""

    def to_internal_value(self, value):
        if isinstance(value, str):
            try:
                parsed = parse_datetime(value.strip())
            except ValueError:
                parsed = None
            if parsed is not None and timezone.is_naive(parsed):
                raise serializers.ValidationError("The time must carry its zone (ISO 8601 with an offset).")
        return super().to_internal_value(value)


class MovementLogInputSerializer(StrictSerializer):
    client_id = serializers.UUIDField(required=False, allow_null=True)
    started_at = ZonedDateTimeField()
    duration_minutes = serializers.IntegerField(
        required=False, allow_null=True, min_value=1, max_value=services.MAX_DURATION_MINUTES
    )
    movements_counted = serializers.IntegerField(
        required=False, allow_null=True, min_value=0, max_value=services.MAX_COUNT
    )
    pattern = serializers.ChoiceField(choices=FetalMovementLog.PATTERN_CHOICES)
    note = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)

    def validate_started_at(self, value):
        return _client_time(value)


class ContractionSessionInputSerializer(StrictSerializer):
    client_id = serializers.UUIDField(required=False, allow_null=True)
    # Checked in the service (order, overlap, plausibility, the sync window).
    contractions = serializers.ListField(child=serializers.JSONField(), allow_empty=False)
    note = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)


class BirthPlanInputSerializer(ValidatedFieldsMixin, StrictSerializer):
    field_rules = {
        "attendant_name": "person_name",
        "transport_contact_name": "person_name",
        "transport_contact_phone": "phone",
        "blood_donor_name": "person_name",
        "blood_donor_phone": "phone",
        "companion_name": "person_name",
        "companion_phone": "phone",
    }

    planned_place = serializers.ChoiceField(choices=guidance.PLACE_CHOICES, required=False)
    planned_organization = serializers.UUIDField(required=False, allow_null=True)
    planned_facility_name = serializers.CharField(required=False, allow_blank=True, max_length=200)
    attendant = serializers.ChoiceField(choices=guidance.ATTENDANT_CHOICES, required=False)
    attendant_name = serializers.CharField(required=False, allow_blank=True, max_length=100)
    transport = serializers.ChoiceField(choices=guidance.TRANSPORT_CHOICES, required=False)
    transport_contact_name = serializers.CharField(required=False, allow_blank=True, max_length=100)
    transport_contact_phone = serializers.CharField(required=False, allow_blank=True, max_length=20)
    money_set_aside = serializers.ChoiceField(choices=guidance.MONEY_CHOICES, required=False, allow_blank=True)
    blood_donor_name = serializers.CharField(required=False, allow_blank=True, max_length=100)
    blood_donor_phone = serializers.CharField(required=False, allow_blank=True, max_length=20)
    companion_name = serializers.CharField(required=False, allow_blank=True, max_length=100)
    companion_phone = serializers.CharField(required=False, allow_blank=True, max_length=20)
    items_ready = serializers.ListField(
        child=serializers.ChoiceField(choices=guidance.ITEM_CODES), required=False, max_length=len(guidance.ITEM_CODES)
    )
    danger_signs_read = serializers.BooleanField(required=False, default=False)
    emergency_contact_ids = serializers.ListField(child=serializers.UUIDField(), required=False, max_length=10)
    other_arrangements = serializers.CharField(required=False, allow_blank=True, max_length=1000)


class BirthPlanReviewSerializer(StrictSerializer):
    note = serializers.CharField(required=False, allow_blank=True, max_length=1000)
