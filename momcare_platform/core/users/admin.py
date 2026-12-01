from django.contrib import admin

from momcare_platform.core.users.models import AuthSession, Role, User


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "description"]
    search_fields = ["code", "name"]


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    list_display = ["email", "first_name", "last_name", "role", "organization", "is_active", "created_at"]
    list_filter = ["is_active", "is_staff", "role", "gender"]
    search_fields = ["email", "first_name", "last_name", "phone"]
    ordering = ["-created_at"]
    readonly_fields = ["created_at", "updated_at", "last_password_change"]
    exclude = ["password", "user_permissions", "groups", "locations"]


@admin.register(AuthSession)
class AuthSessionAdmin(admin.ModelAdmin):
    """Read-only: a session is ended through the API (revoke), which also
    blacklists its refresh token; editing the row here would not."""

    list_display = ["user", "client_type", "device_name", "platform", "last_used_at", "revoked_at", "revoked_reason"]
    list_filter = ["client_type", "platform", "revoked_reason"]
    search_fields = ["user__email", "device_name"]
    exclude = ["current_jti"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
