"""Read-only: adherence rows are her confirmations, changed only through the API."""

from django.contrib import admin

from momcare_platform.modules.pregnancy.adherence.models import (
    ExerciseLog,
    MedicationDose,
    MedicationMissedFlag,
    MedicationSchedule,
)


class _ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(MedicationSchedule)
class MedicationScheduleAdmin(_ReadOnly):
    list_display = ("id", "organization", "start_date", "end_date", "is_active")


@admin.register(MedicationDose)
class MedicationDoseAdmin(_ReadOnly):
    list_display = ("id", "organization", "scheduled_date", "slot", "status")
    list_filter = ("status",)


@admin.register(MedicationMissedFlag)
class MedicationMissedFlagAdmin(_ReadOnly):
    list_display = ("id", "organization", "first_missed_day", "raised_at", "cleared_at")


@admin.register(ExerciseLog)
class ExerciseLogAdmin(_ReadOnly):
    list_display = ("id", "organization", "item_key", "log_date", "done")
