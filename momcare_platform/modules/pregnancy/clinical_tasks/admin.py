from django.contrib import admin

from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask, ShiftHandover


class _ReadOnly(admin.ModelAdmin):
    """Staff work records: written through the API (its reach and rules), never
    deleted."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ClinicalTask)
class ClinicalTaskAdmin(_ReadOnly):
    list_display = ["created_at", "title", "status", "priority", "organization", "location", "due_at"]
    list_filter = ["status", "priority", "source"]
    raw_id_fields = [
        "organization",
        "location",
        "patient",
        "pregnancy",
        "assigned_to",
        "created_by",
        "completed_by",
        "cancelled_by",
    ]


@admin.register(ShiftHandover)
class ShiftHandoverAdmin(_ReadOnly):
    list_display = ["shift_end", "status", "organization", "location", "from_staff", "to_staff"]
    list_filter = ["status"]
    raw_id_fields = ["organization", "location", "from_staff", "to_staff", "acknowledged_by"]
