from django.contrib import admin

from momcare_platform.modules.pregnancy.reminders.models import ClinicalReminderAction


@admin.register(ClinicalReminderAction)
class ClinicalReminderActionAdmin(admin.ModelAdmin):
    """Read-only: the reminder history is append-only (in the database too)."""

    list_display = ["created_at", "code", "action", "organization", "pregnancy", "done_on", "dose_number"]
    list_filter = ["code", "action"]
    raw_id_fields = ["organization", "patient", "pregnancy", "lab_result", "recorded_by"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
