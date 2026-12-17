"""The Django admin's sign-in, held to the API sign-in's rules (review batch 41).

``/admin/`` reads every tenant under the RLS bypass, yet its stock login asked
for the password only: an account with an authenticator got in without its
code, guesses were never limited, and nothing reached the security centre's
record. This form adds the same per-address failure limit and auth events as
``LoginView``, and an account with an authenticator must give its code (or a
recovery code) as well.
"""

from __future__ import annotations

from django import forms
from django.conf import settings
from django.contrib.admin.forms import AdminAuthenticationForm
from django.core.exceptions import ValidationError

from momcare_platform.core.common.throttling import LoginFailureLimiter
from momcare_platform.core.users import auth_events, mfa
from momcare_platform.core.users.models import AuthEvent, User

CODE_NEEDED = "Enter the code from your authenticator app (or a recovery code)."
LOCKED = "Too many failed sign-in attempts for this account. Try again later."
ENROL_FIRST = (
    "Two-factor sign-in is required. Set up your authenticator in the MomCare console first, then sign in here."
)


def _platform_account(user) -> bool:
    return bool(
        user.is_superuser or getattr(getattr(user, "role", None), "code", None) == settings.ROLE_PLATFORM_ADMIN
    )


def _account(email: str):
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

    with bypass_rls():
        return User.objects.filter(email__iexact=email).select_related("role").first() if email else None


class AdminLoginForm(AdminAuthenticationForm):
    otp = forms.CharField(
        label="Authenticator code",
        required=False,
        max_length=64,
        help_text="Only if two-step sign-in is on for this account.",
        widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric"}),
    )

    def clean(self):
        email = (self.data.get("username") or "").strip().lower()
        LoginFailureLimiter.serialize(email)
        if email and LoginFailureLimiter.is_locked(email):
            auth_events.record(
                AuthEvent.KIND_LOGIN_LOCKED_OUT, request=self.request, user=_account(email), email=email
            )
            raise ValidationError(LOCKED, code="locked")
        try:
            cleaned = super().clean()
        except ValidationError:
            LoginFailureLimiter.record_failure(email)
            auth_events.record(
                AuthEvent.KIND_LOGIN_FAILED,
                request=self.request,
                user=_account(email),
                email=email,
                reason="admin_login",
            )
            raise
        user = self.get_user()
        if user is not None and mfa.is_enrolled(user):
            code = (self.cleaned_data.get("otp") or "").strip()
            if not code or mfa.verify_code(user, code=code, recovery_code=code) is None:
                LoginFailureLimiter.record_failure(email)
                auth_events.record(AuthEvent.KIND_MFA_FAILED, request=self.request, user=user, reason="admin_login")
                raise ValidationError(CODE_NEEDED, code="mfa_required")
        elif user is not None and settings.MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED and _platform_account(user):
            # Review batch 55: with two-factor sign-in required, the console
            # refused an account without an authenticator while /admin/ -- which
            # reads every hospital -- let it in on the password alone.
            raise ValidationError(ENROL_FIRST, code="mfa_required")
        LoginFailureLimiter.reset(email)
        return cleaned
