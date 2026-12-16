from django.contrib import admin

from momcare_platform.core.users.admin_login import AdminLoginForm
from momcare_platform.core.users.models import AuthSession, Role, User

# Review batch 41: the admin sign-in keeps the API sign-in's limits and asks an
# enrolled account for its authenticator code.
admin.site.login_form = AdminLoginForm
admin.site.login_template = "users/admin_login.html"


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "description"]
    search_fields = ["code", "name"]

    def get_readonly_fields(self, request, obj=None):
        # settings.ROLE_* and portal_for match the code: renaming one shut every
        # holder out (403 role_not_supported).
        return ["code"] if obj is not None else []

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    list_display = ["email", "first_name", "last_name", "role", "organization", "is_active", "created_at"]
    list_filter = ["is_active", "is_staff", "role", "gender"]
    search_fields = ["email", "first_name", "last_name", "phone"]
    ordering = ["-created_at"]
    readonly_fields = ["created_at", "updated_at", "last_password_change"]
    exclude = ["password", "user_permissions", "groups", "locations"]

    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            # Her hospital moves only by a transfer; an NGO account stays its NGO's.
            fields += ["organization", "ngo"]
            if obj.last_login is not None or obj.has_usable_password():
                # An account in use keeps its sign-in address (12 Dec 2026 rule).
                fields.append("email")
        return fields

    def has_delete_permission(self, request, obj=None):
        # Accounts are deactivated, never erased: a delete nulled who
        # acknowledged alerts, and failed with a 500 on the append-only
        # sign-in history of anyone who ever signed in.
        return False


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
