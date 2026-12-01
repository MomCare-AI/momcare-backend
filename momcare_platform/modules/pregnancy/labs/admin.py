"""Read-only: lab results are clinical records (never edited or deleted, like
readings), and a review changes only through Verify/Reject in the API."""

from django.contrib import admin

from momcare_platform.modules.pregnancy.labs.models import LabResult, LabReview


class _ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LabReview)
class LabReviewAdmin(_ReadOnly):
    list_display = ("id", "organization", "status", "source", "created_at", "reviewed_at")
    list_filter = ("status", "source")


@admin.register(LabResult)
class LabResultAdmin(_ReadOnly):
    list_display = ("id", "organization", "analyte", "value", "unit", "collected_on", "verified_at")
    list_filter = ("analyte",)
