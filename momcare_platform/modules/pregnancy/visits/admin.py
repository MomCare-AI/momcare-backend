from django.contrib import admin

from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit


@admin.register(ClinicalVisit)
class ClinicalVisitAdmin(admin.ModelAdmin):
    """Read-only: a visit is corrected by its clinician within 24 hours through
    the API, and never deleted (records are never physically deleted)."""

    list_display = ["visited_at", "kind", "organization", "pregnancy", "contact_number", "weight_kg"]
    list_filter = ["kind"]
    raw_id_fields = [
        "organization",
        "patient",
        "pregnancy",
        "location",
        "appointment",
        "reading",
        "recorded_by",
        "updated_by",
    ]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
