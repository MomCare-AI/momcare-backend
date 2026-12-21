from __future__ import annotations

from rest_framework import serializers

from momcare_platform.modules.pregnancy.appointments import video
from momcare_platform.modules.pregnancy.appointments.models import (
    MODE_CHOICES,
    MODE_VIDEO,
    TYPE_CHOICES,
    Appointment,
    AvailabilitySlot,
)
from momcare_platform.modules.pregnancy.appointments.services import MAX_WEEKLY_DAYS

REASON_MAX = 500


def _staff_name(staff) -> str:
    user = getattr(staff, "user", None)
    return (user.get_full_name() or user.email) if user else ""


class _ZonedDateTimeField(serializers.DateTimeField):
    """A slot time must say its zone (review batch 45): a bare "09:00" was read
    as 09:00 UTC, 14:00 at a Pakistani hospital. The portal always sends one."""

    def to_internal_value(self, value):
        if isinstance(value, str):
            from django.utils.dateparse import parse_datetime  # noqa: PLC0415

            try:
                parsed = parse_datetime(value.strip())
            except ValueError:
                parsed = None
            if parsed is not None and parsed.tzinfo is None:
                raise serializers.ValidationError("Give the time with its time zone, e.g. 2026-12-20T09:00:00+05:00.")
        return super().to_internal_value(value)


class SlotWriteSerializer(serializers.Serializer):
    location = serializers.UUIDField(required=False)
    staff = serializers.UUIDField(required=False)
    starts_at = _ZonedDateTimeField(required=False)
    ends_at = _ZonedDateTimeField(required=False)
    appointment_type = serializers.ChoiceField(choices=TYPE_CHOICES, required=False, allow_blank=True)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=300)
    # Phase 19: a video slot (needs the hospital's teleconsult switch).
    mode = serializers.ChoiceField(choices=MODE_CHOICES, required=False)


class WeeklySlotsSerializer(serializers.Serializer):
    """``POST /api/availability-slots/bulk/``: a weekly pattern of slots. Times
    are wall-clock in the location's zone; the slot fields are the single
    create's (``SlotWriteSerializer``)."""

    location = serializers.UUIDField()
    staff = serializers.UUIDField(required=False)
    appointment_type = serializers.ChoiceField(choices=TYPE_CHOICES, required=False, allow_blank=True)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=300)
    mode = serializers.ChoiceField(choices=MODE_CHOICES, required=False)
    days_of_week = serializers.ListField(
        child=serializers.IntegerField(min_value=0, max_value=6), allow_empty=False, max_length=7
    )
    start_time = serializers.TimeField(input_formats=["%H:%M"])
    end_time = serializers.TimeField(input_formats=["%H:%M"])
    slot_minutes = serializers.IntegerField(min_value=10, max_value=120)
    from_date = serializers.DateField()
    to_date = serializers.DateField()
    preview = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        if attrs["end_time"] <= attrs["start_time"]:
            raise serializers.ValidationError({"end_time": ["Must be after the start time."]})
        if attrs["to_date"] < attrs["from_date"]:
            raise serializers.ValidationError({"to_date": ["Must be on or after from_date."]})
        if attrs["to_date"].year > 2100:
            raise serializers.ValidationError({"to_date": ["Use a date before 2100."]})
        if (attrs["to_date"] - attrs["from_date"]).days > MAX_WEEKLY_DAYS:
            raise serializers.ValidationError({"to_date": [f"At most {MAX_WEEKLY_DAYS} days after from_date."]})
        return attrs


class SlotSerializer(serializers.ModelSerializer):
    location_id = serializers.UUIDField(read_only=True)
    location_name = serializers.CharField(source="location.name", read_only=True)
    staff_id = serializers.UUIDField(read_only=True)
    staff_name = serializers.SerializerMethodField()
    appointment_type_display = serializers.CharField(source="get_appointment_type_display", read_only=True)
    is_booked = serializers.SerializerMethodField()

    class Meta:
        model = AvailabilitySlot
        fields = [
            "id",
            "location_id",
            "location_name",
            "staff_id",
            "staff_name",
            "starts_at",
            "ends_at",
            "appointment_type",
            "appointment_type_display",
            "capacity",
            "notes",
            "mode",
            "is_active",
            "is_booked",
            "created_at",
        ]
        read_only_fields = fields

    def get_staff_name(self, obj) -> str:
        return _staff_name(obj.staff)

    def get_is_booked(self, obj) -> bool:
        held = getattr(obj, "_is_booked", None)
        if held is not None:
            return bool(held)
        return obj.appointments.filter(status__in=Appointment.HOLDS_SLOT).exists()


class MySlotSerializer(serializers.ModelSerializer):
    """A bookable slot as her app sees it."""

    location_id = serializers.UUIDField(read_only=True)
    location_name = serializers.CharField(source="location.name", read_only=True)
    # The clinician's Staff id: her app can group slots by doctor and ask for one
    # doctor's slots (?staff=) -- she picks a doctor for this appointment only, never
    # her care team, which clinicians set (11 Dec 2026).
    staff_id = serializers.UUIDField(read_only=True)
    staff_name = serializers.SerializerMethodField()
    appointment_type_display = serializers.CharField(source="get_appointment_type_display", read_only=True)

    class Meta:
        model = AvailabilitySlot
        fields = [
            "id",
            "location_id",
            "location_name",
            "staff_id",
            "staff_name",
            "starts_at",
            "ends_at",
            "appointment_type",
            "appointment_type_display",
            "mode",
        ]
        read_only_fields = fields

    def get_staff_name(self, obj) -> str:
        return _staff_name(obj.staff)


_COMMON = [
    "id",
    "appointment_type",
    "appointment_type_display",
    "status",
    "status_display",
    "starts_at",
    "ends_at",
    "location_id",
    "location_name",
    "staff_name",
    "reason",
    "slot_id",
    "rescheduled_from_id",
    "cancelled_at",
    "cancel_reason",
    "created_at",
    # Phase 19: in person or by video; for a video one, when its link opens and
    # closes. The link itself is served only by the join endpoints.
    "mode",
    "join_window",
]


class AppointmentSerializer(serializers.ModelSerializer):
    appointment_type_display = serializers.CharField(source="get_appointment_type_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    location_id = serializers.UUIDField(read_only=True)
    location_name = serializers.CharField(source="location.name", read_only=True)
    staff_id = serializers.UUIDField(read_only=True)
    staff_name = serializers.SerializerMethodField()
    slot_id = serializers.UUIDField(read_only=True)
    rescheduled_from_id = serializers.UUIDField(read_only=True, allow_null=True)
    patient_id = serializers.UUIDField(read_only=True)
    pregnancy_id = serializers.UUIDField(read_only=True, allow_null=True)
    patient_name = serializers.CharField(source="patient.full_name", read_only=True, default="")
    mrn = serializers.CharField(source="patient.mrn", read_only=True, default="")
    join_window = serializers.SerializerMethodField()

    class Meta:
        model = Appointment
        fields = [
            *_COMMON,
            "staff_id",
            "patient_id",
            "pregnancy_id",
            "patient_name",
            "mrn",
            "staff_notes",
            "no_show_marked_at",
            "completed_at",
            "reminder_sent_at",
            "video_provider",
            "video_terms_version",
            "video_terms_acknowledged_at",
            "patient_joined_at",
            "staff_joined_at",
        ]
        read_only_fields = fields

    def get_staff_name(self, obj) -> str:
        return _staff_name(obj.staff)

    def get_join_window(self, obj) -> dict | None:
        if obj.mode != MODE_VIDEO:
            return None
        from momcare_platform.modules.pregnancy.appointments.services import join_window  # noqa: PLC0415

        opens, closes = join_window(obj)
        return {"opens_at": opens, "closes_at": closes}


class MyAppointmentSerializer(AppointmentSerializer):
    """Hers: no staff notes, no MRN, no audit fields."""

    class Meta(AppointmentSerializer.Meta):
        fields = list(_COMMON)
        read_only_fields = fields


class _VideoTermsFields(serializers.Serializer):
    """Her per-booking acknowledgement of the video-call terms (Phase 19,
    design X5): needed to book a video slot; staff booking for her confirm she
    agreed."""

    video_terms_acknowledged = serializers.BooleanField(required=False, default=False)
    video_terms_version = serializers.CharField(required=False, allow_blank=True, max_length=32)

    def validate_video_terms_version(self, value):
        if value and value not in video.terms_versions():
            raise serializers.ValidationError(f"Unknown terms version. Known: {', '.join(video.terms_versions())}.")
        return value

    def video_terms(self) -> dict:
        data = self.validated_data
        return {
            "acknowledged": data.get("video_terms_acknowledged") is True,
            "version": data.get("video_terms_version"),
        }


class BookSerializer(_VideoTermsFields):
    slot = serializers.UUIDField()
    appointment_type = serializers.ChoiceField(choices=TYPE_CHOICES, required=False)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=REASON_MAX)


class StaffBookSerializer(BookSerializer):
    patient = serializers.UUIDField()


class RescheduleSerializer(_VideoTermsFields):
    slot = serializers.UUIDField()
    reason = serializers.CharField(required=False, allow_blank=True, max_length=REASON_MAX)


class CancelSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=REASON_MAX)


class AppointmentUpdateSerializer(serializers.Serializer):
    staff_notes = serializers.CharField(required=False, allow_blank=True, max_length=4000)
    status = serializers.ChoiceField(choices=[Appointment.STATUS_COMPLETED], required=False)
