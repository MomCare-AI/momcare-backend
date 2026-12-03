from django.contrib import admin

from momcare_platform.modules.pregnancy.delivery.models import BirthRecord, Newborn


class _ReadOnly(admin.ModelAdmin):
    """Read-only: a birth record is corrected by a clinician within 72 hours
    through the API, and never deleted (records are never physically deleted)."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BirthRecord)
class BirthRecordAdmin(_ReadOnly):
    list_display = ["delivered_at", "organization", "pregnancy", "mode", "place"]
    list_filter = ["mode", "place"]
    raw_id_fields = ["organization", "patient", "pregnancy", "recorded_by", "updated_by"]


@admin.register(Newborn)
class NewbornAdmin(_ReadOnly):
    list_display = ["birth_record", "order", "outcome", "sex", "birth_weight_g"]
    list_filter = ["outcome"]
    raw_id_fields = ["organization", "pregnancy", "birth_record"]
