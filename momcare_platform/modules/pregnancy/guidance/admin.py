from django.contrib import admin

from momcare_platform.modules.pregnancy.guidance.models import PatientInstruction, PregnancyTip


@admin.register(PatientInstruction)
class PatientInstructionAdmin(admin.ModelAdmin):
    """Read-only: an instruction is part of her record."""

    list_display = ("id", "organization", "category", "created_at", "is_active", "read_at")
    list_filter = ("category", "is_active")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PregnancyTip)
class PregnancyTipAdmin(admin.ModelAdmin):
    """Platform content: editable here, never deleted (deactivate instead)."""

    list_display = ("title_en", "week_from", "week_to", "source_name", "is_active")
    list_filter = ("is_active",)

    def has_delete_permission(self, request, obj=None):
        return False
