"""Django admin: read-only views for the platform team (no add, change or
delete -- cases, events, grants and notes are records, and the API owns every
transition)."""

from django.contrib import admin

from momcare_platform.modules.pregnancy.emergencies.models import (
    Ambulance,
    CoordinationNote,
    EmergencyAccessGrant,
    EmergencyCase,
    EmergencyEvent,
)


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(EmergencyCase)
class EmergencyCaseAdmin(ReadOnlyAdmin):
    list_display = ("id", "source", "status", "severity", "owner_ngo", "requested_at", "transport_escalated_at")
    list_filter = ("status", "source", "severity")


@admin.register(EmergencyEvent)
class EmergencyEventAdmin(ReadOnlyAdmin):
    list_display = ("case", "event_type", "side", "created_at")


@admin.register(EmergencyAccessGrant)
class EmergencyAccessGrantAdmin(ReadOnlyAdmin):
    list_display = ("case", "ngo", "granted_at", "expires_at", "revoked_at", "revoke_reason")


@admin.register(Ambulance)
class AmbulanceAdmin(ReadOnlyAdmin):
    list_display = ("registration_number", "ngo", "vehicle_type", "status", "is_active")


@admin.register(CoordinationNote)
class CoordinationNoteAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "ngo", "organization", "side", "case", "band_loan")
