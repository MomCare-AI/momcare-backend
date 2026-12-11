"""Read-only: her food log is her own account of what she ate (she edits it in
the app, today and yesterday only); no list shows food names."""

from django.contrib import admin

from momcare_platform.modules.pregnancy.nutrition.models import HydrationEntry, MealEntry, MealPhoto


class _ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(MealEntry)
class MealEntryAdmin(_ReadOnly):
    list_display = ("id", "organization", "log_date", "meal_slot", "source", "provider", "is_deleted")
    list_filter = ("source", "provider", "meal_slot")


@admin.register(MealPhoto)
class MealPhotoAdmin(_ReadOnly):
    list_display = ("id", "organization", "log_date", "status", "engine", "photo_kept")
    list_filter = ("status", "engine")


@admin.register(HydrationEntry)
class HydrationEntryAdmin(_ReadOnly):
    list_display = ("id", "organization", "log_date", "amount_ml", "drink", "is_deleted")
    list_filter = ("drink",)
