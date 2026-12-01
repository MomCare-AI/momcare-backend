"""Read-only: a symptom report is her own words at a moment in time."""

from django.contrib import admin

from momcare_platform.modules.pregnancy.symptoms.models import SymptomReport


@admin.register(SymptomReport)
class SymptomReportAdmin(admin.ModelAdmin):
    list_display = ("id", "organization", "severity", "reported_at")
    list_filter = ("severity",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
