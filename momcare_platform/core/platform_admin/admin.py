from django.contrib import admin

from momcare_platform.core.platform_admin.models import PlatformAuditLog


@admin.register(PlatformAuditLog)
class PlatformAuditLogAdmin(admin.ModelAdmin):
    """The platform team's own trail (Phase 9). Read-only: written only by
    ``platform_admin/audit.py``, and append-only in the database too."""

    list_display = ["created_at", "actor_email", "action", "target_type", "target_label"]
    list_filter = ["action", "target_type"]
    search_fields = ["actor_email", "target_label", "note"]
    date_hierarchy = "created_at"
    ordering = ["-created_at"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
