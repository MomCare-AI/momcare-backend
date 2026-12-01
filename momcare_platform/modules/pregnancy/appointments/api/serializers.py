from __future__ import annotations

from rest_framework import serializers

from momcare_platform.modules.pregnancy.appointments.models import TYPE_CHOICES, Appointment, AvailabilitySlot

REASON_MAX = 500


def _staff_name(staff) -> str:
    user = getattr(staff, "user", None)
    return (user.get_full_name() or user.email) if user else ""


class SlotWriteSerializer(serializers.Serializer):
    location = serializers.UUIDField(required=False)
    staff = serializers.UUIDField(required=False)
    starts_at = serializers.DateTimeField(required=False)
    ends_at = serializers.DateTimeField(required=False)
    appointment_type = serializers.ChoiceField(choices=TYPE_CHOICES, required=False, allow_blank=True)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=300)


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
    staff_name = serializers.SerializerMethodField()
    appointment_type_display = serializers.CharField(source="get_appointment_type_display", read_only=True)

    class Meta:
        model = AvailabilitySlot
        fields = [
            "id",
            "location_id",
            "location_name",
            "staff_name",
            "starts_at",
            "ends_at",
            "appointment_type",
            "appointment_type_display",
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
    patient_name = serializers.CharField(source="patient.full_name", read_only=True)
    mrn = serializers.CharField(source="patient.mrn", read_only=True, default="")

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
        ]
        read_only_fields = fields

    def get_staff_name(self, obj) -> str:
        return _staff_name(obj.staff)


class MyAppointmentSerializer(AppointmentSerializer):
    """Hers: no staff notes, no MRN, no audit fields."""

    class Meta(AppointmentSerializer.Meta):
        fields = list(_COMMON)
        read_only_fields = fields


class BookSerializer(serializers.Serializer):
    slot = serializers.UUIDField()
    appointment_type = serializers.ChoiceField(choices=TYPE_CHOICES, required=False)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=REASON_MAX)


class StaffBookSerializer(BookSerializer):
    patient = serializers.UUIDField()


class RescheduleSerializer(serializers.Serializer):
    slot = serializers.UUIDField()
    reason = serializers.CharField(required=False, allow_blank=True, max_length=REASON_MAX)


class CancelSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=REASON_MAX)


class AppointmentUpdateSerializer(serializers.Serializer):
    staff_notes = serializers.CharField(required=False, allow_blank=True, max_length=4000)
    status = serializers.ChoiceField(choices=[Appointment.STATUS_COMPLETED], required=False)
