from django.contrib import admin

from momcare_platform.core.notifications.models import EmailOutbox, Notification


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    """Read-only: notifications are only ever written by their producers."""

    list_display = ["recipient", "organization", "notification_type", "message", "is_read", "created_at"]
    list_filter = ["notification_type", "is_read", "created_at"]
    search_fields = ["organization__name", "recipient__email", "message"]
    date_hierarchy = "created_at"
    ordering = ["-created_at"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(EmailOutbox)
class EmailOutboxAdmin(admin.ModelAdmin):
    """Read-only record of every alert email decided. The body is never shown
    (it is cleared once sent; the family one held a one-time link)."""

    list_display = ["created_at", "organization", "target_kind", "audience", "recipient_label", "status", "reason"]
    list_filter = ["status", "audience", "target_kind", "created_at"]
    search_fields = ["recipient_label", "to_email", "target_id"]
    exclude = ["body"]
    ordering = ["-created_at"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
