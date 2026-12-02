"""Read-only: a transfer is decided through the API by the two hospitals, its
history and the sender's copy are append-only, and nothing here is deleted."""

from django.contrib import admin

from momcare_platform.modules.pregnancy.transfers.models import (
    PatientTransfer,
    PatientTransferEvent,
    TransferredPatientSnapshot,
)


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PatientTransfer)
class PatientTransferAdmin(ReadOnlyAdmin):
    list_display = ("id", "from_organization_name", "to_organization_name", "status", "requested_at", "completed_at")
    list_filter = ("status", "reason")


@admin.register(PatientTransferEvent)
class PatientTransferEventAdmin(ReadOnlyAdmin):
    list_display = ("transfer", "kind", "side", "actor_name", "created_at")
    list_filter = ("kind", "side")


@admin.register(TransferredPatientSnapshot)
class TransferredPatientSnapshotAdmin(ReadOnlyAdmin):
    list_display = ("patient_name", "organization", "transferred_to_name", "transferred_at", "reading_count")
