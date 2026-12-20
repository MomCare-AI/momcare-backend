"""Two-factor sign-in endpoints (Phase 9). See ``core/users/mfa.py``.

Enrolment and management -- platform admins and, since Phase 23 (opt-in),
hospital and NGO administrators (``CanEnrolMfa``: the role, without the
two-factor condition, since these are the endpoints an admin needs in order to
*meet* that condition):

- ``GET  /api/auth/mfa/``                -- is it on, how many recovery codes are left
- ``POST /api/auth/mfa/setup/``          -- a fresh secret and its provisioning URI
- ``POST /api/auth/mfa/confirm/``        -- ``{code, password}``: turn it on; returns recovery codes once
- ``POST /api/auth/mfa/recovery-codes/`` -- ``{code}``: replace the recovery codes
- ``POST /api/auth/mfa/disable/``        -- ``{password, code}``: turn it off (refused
  while ``MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED`` is on)

Sign-in completion -- anyone holding a valid ``mfa_token`` from login:

- ``POST /api/auth/mfa/verify/``         -- ``{mfa_token, code}`` or
  ``{mfa_token, recovery_code}``: the usual sign-in response (tokens).
"""

from __future__ import annotations

from typing import ClassVar

from django.conf import settings
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.permissions import CanEnrolMfa, user_role_code
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.throttling import AUTH_THROTTLES, LOGIN_THROTTLES, LoginFailureLimiter
from momcare_platform.core.platform_admin import audit
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users import auth_events, mfa, password_check
from momcare_platform.core.users import sessions as auth_sessions
from momcare_platform.core.users.api.auth import _signed_in_response, _tenant_access_error, ip_refusal
from momcare_platform.core.users.models import AuthEvent, AuthSession, User

INVALID_TOKEN = {
    "detail": "This sign-in has expired or was already used. Enter your password again.",
    "code": "mfa_token_invalid",
}
INVALID_CODE = {"detail": "That code is not valid.", "code": "invalid_code"}


def _code(request, field: str = "code") -> str:
    value = request.data.get(field) if hasattr(request.data, "get") else ""
    return str(value or "").strip()


def _current_session_id(request) -> str | None:
    return auth_sessions.session_id_from(request.auth)


def _is_platform_admin(user) -> bool:
    return bool(user.is_superuser or user_role_code(user) == settings.ROLE_PLATFORM_ADMIN)


def _required_for(user) -> bool:
    """``MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED`` binds platform admins only: a
    hospital or NGO administrator's two-factor sign-in is their own choice."""
    return bool(settings.MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED and _is_platform_admin(user))


def _audit(request, action: str, metadata: dict | None = None) -> None:
    """Every change is a sign-in event (the security centre's record, for every
    role); a platform admin's is also in the platform audit log (Phase 9)."""
    kind = {"mfa.enabled": AuthEvent.KIND_MFA_ENABLED, "mfa.disabled": AuthEvent.KIND_MFA_DISABLED}.get(action)
    if kind:
        auth_events.record(kind, request=request, user=request.user)
    if not _is_platform_admin(request.user):
        return
    audit.record(
        actor=request.user,
        action=action,
        target_type=PlatformAuditLog.TARGET_USER,
        target_id=request.user.pk,
        target_label=request.user.email,
        metadata=metadata,
        request=request,
    )


class MFAManagementView(APIView):
    permission_classes = [IsAuthenticated, CanEnrolMfa]


class MFAStatusView(MFAManagementView):
    def get(self, request):
        device = mfa.device_for(request.user)
        confirmed = device is not None and device.is_confirmed
        session_id = _current_session_id(request)
        return Response(
            {
                "enabled": confirmed,
                "pending_setup": device is not None and not confirmed,
                "confirmed_at": device.confirmed_at if device is not None and confirmed else None,
                "recovery_codes_remaining": mfa.recovery_codes_remaining(request.user) if confirmed else 0,
                "required": _required_for(request.user),
                "this_session_verified": bool(
                    session_id and AuthSession.objects.filter(pk=session_id, mfa_verified=True).exists()
                ),
            }
        )


class MFASetupView(MFAManagementView):
    """Returns the secret once, as text and as an ``otpauth://`` URI to show as
    a QR code. Nothing changes for sign-in until ``confirm``."""

    def post(self, request):
        try:
            body = mfa.start_enrolment(request.user)
        except mfa.MFAError as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=status.HTTP_409_CONFLICT)
        return Response(body, status=status.HTTP_201_CREATED)


@method_decorator(csrf_exempt, name="dispatch")
class MFAConfirmView(MFAManagementView):
    """The first code from the app turns two-factor on. This session counts as
    verified (the admin has just proved both factors), every *other* session
    of the account ends, and the ten recovery codes are returned -- once."""

    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        # Review batch 49: the password too. With a code alone, a stolen
        # session could switch it on with ITS authenticator, sign every other
        # session out, and lock the real owner out (a password reset does not
        # clear an authenticator).
        password = request.data.get("password") if hasattr(request.data, "get") else None
        checked = password_check.check_own_password(request, password)
        if checked == password_check.LOCKED:
            return password_check.locked_response(request)
        if checked == password_check.WRONG_PASSWORD:
            return Response(
                {"detail": "Your password is not correct.", "code": "invalid_password"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            codes = mfa.confirm_enrolment(request.user, _code(request))
        except mfa.MFAError as exc:
            http = status.HTTP_409_CONFLICT if exc.code == "mfa_already_enabled" else status.HTTP_400_BAD_REQUEST
            return Response({"detail": str(exc), "code": exc.code}, status=http)
        current = _current_session_id(request)
        if current:
            AuthSession.objects.filter(pk=current, user=request.user).update(mfa_verified=True)
        ended = auth_sessions.revoke_all(request.user, AuthSession.REVOKED_MFA_CHANGED, except_session_id=current)
        _audit(request, "mfa.enabled", {"other_sessions_ended": ended})
        return Response(
            {
                "enabled": True,
                "recovery_codes": codes,
                "detail": "Two-factor sign-in is on. Store these recovery codes somewhere safe; they are shown once.",
            }
        )


@method_decorator(csrf_exempt, name="dispatch")
class MFARecoveryCodesView(MFAManagementView):
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        if not mfa.is_enrolled(request.user):
            return Response(
                {"detail": "Two-factor sign-in is not on for this account.", "code": "mfa_not_enabled"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if password_check.code_attempts_locked(request):
            return password_check.locked_response(request)
        try:
            codes = mfa.regenerate_recovery_codes(request.user, _code(request))
        except mfa.MFAError as exc:
            if exc.code == "invalid_code":
                password_check.count_wrong_code(request)
            return Response({"detail": str(exc), "code": exc.code}, status=status.HTTP_400_BAD_REQUEST)
        _audit(request, "mfa.recovery_codes_regenerated")
        return Response({"recovery_codes": codes})


@method_decorator(csrf_exempt, name="dispatch")
class MFADisableView(MFAManagementView):
    """Needs the password *and* a current code (or a recovery code), so a
    session left open on a shared screen cannot switch it off. Refused while
    the platform requires two-factor sign-in."""

    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        if _required_for(request.user):
            return Response(
                {"detail": "Two-factor sign-in is required on this platform.", "code": "mfa_required"},
                status=status.HTTP_403_FORBIDDEN,
            )
        if not mfa.is_enrolled(request.user):
            return Response(
                {"detail": "Two-factor sign-in is not on for this account.", "code": "mfa_not_enabled"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        password = request.data.get("password") if hasattr(request.data, "get") else None
        checked = password_check.check_own_password(request, password)
        if checked == password_check.LOCKED:
            return password_check.locked_response(request)
        if checked == password_check.WRONG_PASSWORD:
            return Response(
                {"detail": "Your password is not correct.", "code": "invalid_password"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if password_check.code_attempts_locked(request):
            return password_check.locked_response(request)
        if mfa.verify_code(request.user, code=_code(request), recovery_code=_code(request, "recovery_code")) is None:
            password_check.count_wrong_code(request)
            return Response(INVALID_CODE, status=status.HTTP_400_BAD_REQUEST)
        mfa.disable(request.user)
        current = _current_session_id(request)
        ended = auth_sessions.revoke_all(request.user, AuthSession.REVOKED_MFA_CHANGED, except_session_id=current)
        _audit(request, "mfa.disabled", {"other_sessions_ended": ended})
        return Response({"enabled": False, "detail": "Two-factor sign-in is off."})


@method_decorator(csrf_exempt, name="dispatch")
class MFAVerifyView(APIView):
    """The second half of signing in for an account with two-factor on.

    The ``mfa_token`` from login proves the password step (signed, 5 minutes,
    single use). A wrong code counts as a failed sign-in for the account
    (``LoginFailureLimiter``), so codes cannot be guessed faster than
    passwords; the token stays usable for another try until it expires.
    """

    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    permission_classes = [AllowAny]
    throttle_classes = LOGIN_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        payload = mfa.read_login_token(_code(request, "mfa_token"))
        if payload is None:
            return Response(INVALID_TOKEN, status=status.HTTP_401_UNAUTHORIZED)
        if payload.get("c") != auth_sessions.client_type_for(request):
            return Response(
                {"detail": "Finish signing in on the same app you started on.", "code": "client_mismatch"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        with bypass_rls():
            user = User.objects.filter(pk=payload["u"], is_active=True).select_related("organization").first()
        if user is None:
            return Response(INVALID_TOKEN, status=status.HTTP_401_UNAUTHORIZED)

        LoginFailureLimiter.serialize(user.email)
        if LoginFailureLimiter.is_locked(user.email):
            wait = LoginFailureLimiter.retry_after(user.email)
            auth_events.record(AuthEvent.KIND_LOGIN_LOCKED_OUT, request=request, user=user, reason="mfa")
            return Response(
                {
                    "detail": f"Too many failed sign-in attempts for this account. Try again in {wait} seconds.",
                    "retry_after": wait,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
                headers={"Retry-After": str(wait)},
            )

        code, recovery_code = _code(request), _code(request, "recovery_code")
        if not code and not recovery_code:
            return Response(
                {"detail": "Enter the code from your authenticator app, or a recovery code."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # Review batch 62: before the code is checked -- from a refused address
        # the recovery code was spent (and audited as used) for a sign-in that
        # the allow-list then refused.
        outside = ip_refusal(request, user)
        if outside is not None:
            return outside
        method = mfa.verify_code(user, code=code, recovery_code=recovery_code)
        if method is None:
            LoginFailureLimiter.record_failure(user.email)
            auth_events.record(AuthEvent.KIND_MFA_FAILED, request=request, user=user, reason="invalid_code")
            return Response(INVALID_CODE, status=status.HTTP_400_BAD_REQUEST)
        LoginFailureLimiter.reset(user.email)
        if not mfa.spend_login_token(payload):
            # A parallel verify with the same token finished first.
            return Response(INVALID_TOKEN, status=status.HTTP_401_UNAUTHORIZED)

        with bypass_rls():
            gate = _tenant_access_error(user)
        if gate is not None:
            return Response(gate, status=status.HTTP_403_FORBIDDEN)

        extra: dict = {"mfa_method": method}
        if method == "recovery_code":
            extra["recovery_codes_remaining"] = mfa.recovery_codes_remaining(user)
        if method == "recovery_code" and _is_platform_admin(user):
            audit.record(
                actor=user,
                action="mfa.recovery_code_used",
                target_type=PlatformAuditLog.TARGET_USER,
                target_id=user.pk,
                target_label=user.email,
                metadata={"remaining": extra["recovery_codes_remaining"]},
                request=request,
            )
        return _signed_in_response(request, user, extra, mfa_verified=True)
