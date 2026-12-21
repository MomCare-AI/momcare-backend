"""Read-only, and without the text: a message is her (or her care team's)
words, read in the portal, never in Django admin."""

from django.contrib import admin

from momcare_platform.modules.pregnancy.messaging.models import CareMessage


@admin.register(CareMessage)
class CareMessageAdmin(admin.ModelAdmin):
    list_display = ("id", "organization", "direction", "urgent", "due_at", "handled_at", "created_at")
    list_filter = ("direction", "urgent", "handled_how")
    exclude = ("text",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
