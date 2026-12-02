"""Django admin for the band programme (Phase 10A): read-only views for the
platform team. Changes go through the NGO portal's rules; nothing is deleted."""

from django.contrib import admin

from momcare_platform.modules.pregnancy.bands.models import BandApplication, BandEvent, BandLoan, NgoTask


class _ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(BandApplication)
class BandApplicationAdmin(_ReadOnly):
    list_display = ("id", "ngo", "source", "status", "created_at")
    list_filter = ("status", "source")


@admin.register(BandLoan)
class BandLoanAdmin(_ReadOnly):
    list_display = ("device", "ngo", "borrower_kind", "subsidy_level", "loaned_at", "returned_at")
    list_filter = ("borrower_kind", "subsidy_level")


@admin.register(BandEvent)
class BandEventAdmin(_ReadOnly):
    list_display = ("device", "ngo", "event_type", "created_at")
    list_filter = ("event_type",)


@admin.register(NgoTask)
class NgoTaskAdmin(_ReadOnly):
    list_display = ("title", "ngo", "task_type", "status", "due_at")
    list_filter = ("task_type", "status")
