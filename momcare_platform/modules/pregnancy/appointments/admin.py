"""Read-only: slots and appointments change only through the API's rules
(double-booking locks, status transitions)."""

from django.contrib import admin

from momcare_platform.modules.pregnancy.appointments.models import Appointment, AvailabilitySlot


class _ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AvailabilitySlot)
class AvailabilitySlotAdmin(_ReadOnly):
    list_display = ("id", "organization", "starts_at", "ends_at", "appointment_type", "is_active")


@admin.register(Appointment)
class AppointmentAdmin(_ReadOnly):
    list_display = ("id", "organization", "appointment_type", "starts_at", "status")
    list_filter = ("status", "appointment_type")
