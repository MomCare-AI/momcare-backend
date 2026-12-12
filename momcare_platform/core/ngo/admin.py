"""Django admin for NGOs (Phase 10A): read-mostly. Review decisions go through
the platform console (``ngo/review.py``), so the status and review fields are
read-only here, and nothing is ever deleted."""

from django.contrib import admin

from momcare_platform.core.ngo.models import Ngo, NgoDocument, NgoInfoRequest, NgoServiceArea


class _NoDelete(admin.ModelAdmin):
    def has_delete_permission(self, request, obj=None) -> bool:
        return False


class NgoDocumentInline(admin.TabularInline):
    model = NgoDocument
    extra = 0
    can_delete = False
    fields = ("doc_type", "status", "rejection_reason", "reviewed_at")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None) -> bool:
        return False


class NgoServiceAreaInline(admin.TabularInline):
    model = NgoServiceArea
    extra = 0
    can_delete = False
    fields = ("country_code", "admin1", "admin2", "is_active")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None) -> bool:
        return False


@admin.register(Ngo)
class NgoAdmin(_NoDelete):
    list_display = ("name", "registration_number", "status", "created_at", "verified_at")
    list_filter = ("status",)
    search_fields = ("name", "email", "registration_number", "rep_email")
    readonly_fields = (
        "status",
        "status_reason",
        "reviewed_at",
        "reviewed_by",
        "verified_at",
        "admin_user",
        "band_code",
    )
    raw_id_fields = ("admin1", "admin2")
    inlines = (NgoDocumentInline, NgoServiceAreaInline)


@admin.register(NgoInfoRequest)
class NgoInfoRequestAdmin(_NoDelete):
    list_display = ("ngo", "created_at", "email_status")
    readonly_fields = ("ngo", "message", "requested_by", "email_status", "created_at")

    def has_add_permission(self, request):
        # Sent from the console (which emails the NGO); an empty add form here
        # inserted a NULL ngo (500).
        return False
