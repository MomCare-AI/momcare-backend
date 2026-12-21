from typing import ClassVar

from django.conf import settings
from django.contrib.auth import authenticate
from django.db import transaction
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.settings import api_settings as simplejwt_settings
from rest_framework_simplejwt.tokens import RefreshToken

from momcare_platform.core.common.mail import send_application_received, send_email_otp
from momcare_platform.core.common.permissions import user_role_code
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.throttling import (
    AUTH_THROTTLES,
    LOGIN_THROTTLES,
    REFRESH_THROTTLES,
    LoginFailureLimiter,
)
from momcare_platform.core.media.validation import UploadRejected
from momcare_platform.core.organization.services import store_license_document
from momcare_platform.core.patients import profile as patient_profile
from momcare_platform.core.users import auth_events, mfa, password_check
from momcare_platform.core.users import sessions as auth_sessions
from momcare_platform.core.users.api.serializers import (
    ForgotPasswordSerializer,
    PasswordChangeSerializer,
    PatientRegisterSerializer,
    RegisterSerializer,
    ResetPasswordSerializer,
    UserMeSerializer,
    UserPreferencesSerializer,
    VerifyResetTokenSerializer,
)
from momcare_platform.core.users.models import AuthEvent, AuthSession, User
from momcare_platform.core.users.passwords import send_reset_link
from momcare_platform.core.users.portals import ROLE_NOT_SUPPORTED, portal_or_none

REFRESH_COOKIE = settings.REFRESH_COOKIE_NAME
COOKIE_MAX_AGE = 7 * 24 * 60 * 60  # 7 days, matches JWT REFRESH_TOKEN_LIFETIME


def _cookie_attrs() -> dict:
    """Attributes that must match exactly between setting and deleting the cookie.

    These come from settings rather than being written here, because production
    needs to change them without a code edit. Once the API is served from a
    subdomain of the site — api.example.com against example.com — the cookie
    needs Domain=.example.com or the browser will not send it on the refresh
    call, and the user is silently signed out an hour after logging in.

    A mismatch between set and delete is the other half of the same trap: a
    cookie set with a Domain is not removed by a delete without one, so logout
    would appear to succeed and leave the session alive.
    """
    return {
        "domain": settings.REFRESH_COOKIE_DOMAIN or None,
        "path": settings.REFRESH_COOKIE_PATH,
        "samesite": settings.REFRESH_COOKIE_SAMESITE,
    }


def _tenant_access_error(user) -> dict | None:
    """Block sign-in (and, since Phase 1, refresh) while the user's hospital is
    not cleared for access.

    Returns an error payload, or None when the user may proceed. Platform
    admins have no organization and are never gated — they are created by
    ``createsuperuser``, not by self-registration, and they do the reviewing.
    The messages live in ``organization/access.py``, shared with the
    per-request check in ``TenantAwareJWTAuthentication``.
    """
    from momcare_platform.core.organization.access import access_error_for_organization  # noqa: PLC0415

    # Read the account's own hospital through the bypass: at sign-in no tenant
    # variable is set yet, so under the production role (NOBYPASSRLS) the
    # organization row is invisible and a lazy ``user.organization`` raised
    # DoesNotExist -> 500. It only ever worked because an earlier bypass leaked
    # into the rest of the request, the leak Phase 1 closed (2 Dec 2026 fix;
    # test_login_under_rls.py signs in as such a role).
    with bypass_rls():
        org = user.organization if user.organization_id else None
    if org is None:
        # Phase 10A: an NGO user is gated by their NGO's review status the same
        # way (only a verified NGO signs in; a suspension locks it out).
        if getattr(user, "ngo_id", None):
            from momcare_platform.core.ngo.access import access_error_for_ngo  # noqa: PLC0415
            from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

            # Read through the bypass: at sign-in no tenant variable is set yet,
            # and this reads only the account's own NGO.
            with bypass_rls():
                ngo = Ngo.objects.filter(pk=user.ngo_id).first()
            return access_error_for_ngo(ngo)
        return None
    return access_error_for_organization(org)


def _set_refresh_cookie(response: Response, refresh_token: str) -> None:
    response.set_cookie(
        REFRESH_COOKIE,
        refresh_token,
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        # Secure is settable so it can be switched off for plain-HTTP local work,
        # but it defaults to on: a refresh token sent over HTTP is readable in transit.
        secure=settings.REFRESH_COOKIE_SECURE and not settings.DEBUG,
        **_cookie_attrs(),
    )


@method_decorator(csrf_exempt, name="dispatch")
class RegisterView(APIView):
    """Create a hospital-admin user + their organization in one atomic request.

    Deliberately issues no tokens. The organization starts PENDING and a
    platform admin must verify the hospital against its provincial regulator
    before anyone in that tenant can authenticate — registration here is an
    application, not a sign-up.
    """

    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    permission_classes = [AllowAny]
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        # Phase 9: the licence scan may come with the application (multipart,
        # field ``license_image``). Optional, so the JSON form keeps working.
        license_file = request.FILES.get("license_image") if hasattr(request, "FILES") else None

        # No organization exists yet for this request to belong to — the
        # uniqueness checks in is_valid() and the insert in save() both need
        # to see across every hospital, which is what this request is for.
        # One block, so a refused file undoes the whole application.
        with bypass_rls():
            serializer = RegisterSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            user = serializer.save()
            if license_file is not None:
                try:
                    store_license_document(user.organization, license_file, by=user)
                except UploadRejected as exc:
                    raise ValidationError({"license_image": [str(exc)], "code": exc.code}) from exc

        # Best-effort: the application is already saved, so a mail failure must
        # not turn a successful registration into an error.
        send_application_received(user, user.organization)

        return Response(
            {
                "detail": "Application received. A platform admin will review your hospital.",
                "status": user.organization.status,
                "organization_name": user.organization.name,
                "email": user.email,
            },
            status=status.HTTP_201_CREATED,
        )


@method_decorator(csrf_exempt, name="dispatch")
class LoginView(APIView):
    """Email + password → JWT access token (refresh in HttpOnly cookie).

    Email is deliberately the *only* accepted identifier. A phone number was
    tried and removed: it has no single global format, so the same number
    reaches us as "+923001234567", "0300 1234567" or "03001234567" depending
    on who typed it, and an exact-match lookup authenticates only the one
    spelling used at signup. Matching them properly means normalising every
    number to E.164, which needs a country to interpret a bare national
    number against — a guess this platform has no good way to make for a
    hospital it has never seen. Email has one worldwide format and no such
    ambiguity.
    """

    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    permission_classes = [AllowAny]
    throttle_classes = LOGIN_THROTTLES
    throttle_scope = "auth_login"

    def post(self, request):
        # A JSON array body or a non-text password was a 500 (the password
        # hasher refuses an int): both are the same 400 as a missing field.
        data = request.data if hasattr(request.data, "get") else {}
        email = str(data.get("email", "")).lower().strip()
        password = data.get("password", "")

        if not email or not password or not isinstance(password, str):
            return Response(
                {"detail": "Email and password are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Per-account limit on failed attempts, whatever IP they come from.
        # Checked before authenticate() so a locked account costs no password
        # hash; the answer is the same for an address with no account, so it
        # says nothing about who is registered.
        LoginFailureLimiter.serialize(email)
        if LoginFailureLimiter.is_locked(email):
            wait = LoginFailureLimiter.retry_after(email)
            auth_events.record(AuthEvent.KIND_LOGIN_LOCKED_OUT, request=request, user=_account_for(email), email=email)
            return Response(
                {
                    "detail": f"Too many failed sign-in attempts for this account. Try again in {wait} seconds.",
                    "retry_after": wait,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
                headers={"Retry-After": str(wait)},
            )

        # Nobody's hospital is known until a credential match says who they
        # are — this lookup is inherently cross-tenant, the same way finding
        # anyone by email always is before their identity is established.
        #
        # authenticate() rather than a manual lookup: Django's ModelBackend
        # already hashes the password against a dummy when no user matches,
        # so an unknown address costs the same time as a wrong password and
        # cannot be used to enumerate who has an account here.
        with bypass_rls():
            user = authenticate(request, username=email, password=password)

        if user is None:
            LoginFailureLimiter.record_failure(email)
            # Phase 16: the security centre's record. The account is looked up
            # only to attach the event to it (the answer below is unchanged:
            # nothing tells the caller whether the address is registered).
            auth_events.record(
                AuthEvent.KIND_LOGIN_FAILED,
                request=request,
                user=_account_for(email),
                email=email,
                reason="invalid_credentials",
            )
            return Response(
                {"detail": "Invalid credentials."},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        # Review batch 41: a right password clears the count only when it
        # finishes the sign-in. For an account with an authenticator it is
        # half a sign-in -- clearing here let a caller who knows the password
        # guess codes without end (4 wrong codes, sign in again, 4 more...).
        # MFAVerifyView clears it once a code is right.
        if not mfa.is_enrolled(user):
            LoginFailureLimiter.reset(email)

        if not user.is_active or staff_deactivated(user):
            auth_events.record(AuthEvent.KIND_LOGIN_FAILED, request=request, user=user, reason="inactive")
            return Response(
                {"detail": "Account is inactive."},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Phase 16: an account whose role no app is built for is refused
        # here, before any token exists -- never routed to a guessed portal.
        if portal_or_none(user) is None:
            auth_events.record(AuthEvent.KIND_LOGIN_FAILED, request=request, user=user, reason="role_not_supported")
            return Response(ROLE_NOT_SUPPORTED, status=status.HTTP_403_FORBIDDEN)

        # Patient-only: self-registration is the one signup path where
        # nothing else ever confirmed she owns this address (contrast staff,
        # invited to a specific address by an admin; hospital owners,
        # verified by a human reviewer). Scoped to ROLE_PATIENT deliberately
        # — is_email_verified is never set for any other role, so gating
        # every login on it here would lock out every hospital account that
        # has ever existed.
        if user.role_code == settings.ROLE_PATIENT and not user.is_email_verified:
            auth_events.record(AuthEvent.KIND_LOGIN_FAILED, request=request, user=user, reason="email_unverified")
            return Response(
                {
                    "detail": "Confirm your email before signing in.",
                    "code": "email_unverified",
                    "requires_email_verification": True,
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        gate = _tenant_access_error(user)
        if gate is not None:
            auth_events.record(AuthEvent.KIND_LOGIN_FAILED, request=request, user=user, reason="tenant_access")
            return Response(gate, status=status.HTTP_403_FORBIDDEN)

        refused = ip_refusal(request, user)
        if refused is not None:
            return refused

        # Phase 9: an account with a confirmed authenticator gets no tokens for
        # a password alone. The answer says what to do next and carries a
        # short-lived, single-use proof that the password step passed.
        if mfa.is_enrolled(user):
            return Response(
                {
                    "mfa_required": True,
                    "mfa_token": mfa.issue_login_token(user, auth_sessions.client_type_for(request)),
                    "mfa_methods": ["totp", "recovery_code"],
                    "expires_in": settings.MOMCARE_MFA_LOGIN_TOKEN_SECONDS,
                    "detail": "Enter the code from your authenticator app to finish signing in.",
                },
                status=status.HTTP_200_OK,
            )

        return _signed_in_response(request, user, {})


def ip_refusal(request, user, *, where: str = "sign_in") -> Response | None:
    """Phase 23 (design A6): a platform admin signing in from outside the admin
    IP allow-list (while one is enforced) gets no token -- checked after the
    password (so the answer says nothing to someone without it) and again
    before any token is issued (the two-factor step reaches it too)."""
    from momcare_platform.core.platform_admin import ip_rules  # noqa: PLC0415

    if not ip_rules.is_platform_account(user) or ip_rules.allows(request):
        return None
    ip_rules.record_refusal(request, user, where=where)
    return Response(ip_rules.IP_NOT_ALLOWED, status=status.HTTP_403_FORBIDDEN)


def _account_for(email: str):
    """The account an address belongs to, for attaching an auth event only
    (Phase 16). Under the bypass: no tenant is known before sign-in."""
    if not email:
        return None
    with bypass_rls():
        return User.objects.filter(email__iexact=email).select_related("role").first()


def _record_last_login(user) -> None:
    """Stamp ``last_login`` -- the console's and the NGO team list's "last
    sign-in". ``SIMPLE_JWT["UPDATE_LAST_LOGIN"]`` only acts inside SimpleJWT's
    own token view, which this project does not use (sessions mint the tokens),
    so nothing ever wrote the column and every account read "never".

    Under the bypass because no tenant is set at sign-in: under the production
    role an ordinary update would match zero rows and fail silently. A queryset
    update, not ``save()``: a sign-in is not an edit of the account, so it must
    not move ``updated_at`` or fire the account's save signals.
    """
    now = timezone.now()
    with bypass_rls():
        User.objects.filter(pk=user.pk).update(last_login=now)
    user.last_login = now


def _signed_in_response(request, user, extra: dict, *, mfa_verified: bool = False) -> Response:
    """Start a session and deliver its first tokens -- the end of every sign-in.

    Web (no ``X-Client-Type: mobile``): exactly the response it always was,
    the access token in the body and the refresh token in the HttpOnly cookie.
    Mobile: both tokens in the body and no cookie (proposal P6). The header
    changes how the tokens travel, never what the account may do.
    """
    if portal_or_none(user) is None:
        # Phase 16: never a token for a role no app is built for (also
        # reached after two-factor and email verification).
        auth_events.record(AuthEvent.KIND_LOGIN_FAILED, request=request, user=user, reason="role_not_supported")
        return Response(ROLE_NOT_SUPPORTED, status=status.HTTP_403_FORBIDDEN)
    if not user.is_active or staff_deactivated(user):
        # Also after two-factor (and verify-email): the account is suspended or
        # the hospital deactivated this staff member.
        auth_events.record(AuthEvent.KIND_LOGIN_FAILED, request=request, user=user, reason="inactive")
        return Response({"detail": "Account is inactive."}, status=status.HTTP_403_FORBIDDEN)
    refused = ip_refusal(request, user)
    if refused is not None:
        return refused
    client_type = auth_sessions.client_type_for(request)
    _session, refresh = auth_sessions.start_session(user, request, client_type, mfa_verified=mfa_verified)
    _record_last_login(user)
    auth_events.record(AuthEvent.KIND_LOGIN_SUCCEEDED, request=request, user=user)
    body = {**extra, "access": str(refresh.access_token)}
    if client_type == AuthSession.CLIENT_MOBILE:
        body["refresh"] = str(refresh)
        body["user"] = UserMeSerializer(user).data
        return Response(body)
    body["user"] = UserMeSerializer(user).data
    response = Response(body)
    _set_refresh_cookie(response, str(refresh))
    return response


def staff_deactivated(user) -> bool:
    """A hospital deactivated this staff member (``Staff.is_active``). The
    account itself stays active -- the platform's own suspension is
    ``User.is_active`` and must not be undone by a reactivation -- so sign-in
    checks both. Under the bypass: a yes/no only."""
    from django.apps import apps  # noqa: PLC0415

    with bypass_rls():
        return apps.get_model("staff", "Staff").objects.filter(user_id=user.pk, is_active=False).exists()


class RefreshView(APIView):
    """Read refresh token from HttpOnly cookie and issue a new access token.

    Does not use SimpleJWT's stock ``TokenRefreshSerializer`` — that copies
    whatever claims the old refresh token already carried onto the new
    access token, including ``org_id``. That would let a staff member moved
    to a different hospital keep acting as their old one for the refresh
    token's whole 7-day life, not just the access token's 1 hour. Re-reading
    the user's *current* organization here instead means a reassignment
    self-heals at the very next refresh.

    Phase 4: the token arrives in the cookie (web) or as ``{"refresh": ...}``
    in the body (``X-Client-Type: mobile``), and every refresh token belongs to
    a session (``AuthSession``). A genuine token that is not its session's
    current one has been used before, and ends the session (replay detection).

    The replay path must *keep* the revocation it writes while answering
    with an error, and DRF's exception handler marks the request transaction
    for rollback; ``_refuse`` answers the same way and clears that mark.
    """

    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    permission_classes = [AllowAny]
    # Its own, generous limit -- NOT the default anonymous one (100 a day per
    # address). Every full page load of the web app refreshes once, so a
    # hospital whose staff share one address used up that allowance in a
    # morning and was then refused for hours, which signed everyone out. A
    # refresh token is a signed secret, so the limit only has to stop a flood.
    throttle_classes = REFRESH_THROTTLES
    throttle_scope = "auth_refresh"

    def post(self, request):
        client_type = auth_sessions.client_type_for(request)
        if client_type == AuthSession.CLIENT_MOBILE:
            raw = request.data.get("refresh") if hasattr(request.data, "get") else None
            if not raw or not isinstance(raw, str):
                return Response(
                    {"detail": 'Refresh token missing: send it as {"refresh": "..."}.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            raw = request.COOKIES.get(REFRESH_COOKIE)
            if not raw:
                return Response(
                    {"detail": "Refresh token cookie missing."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        try:
            old_refresh = RefreshToken(raw)  # type: ignore[arg-type]
        except TokenError as exc:
            # Refused -- most often because it was already rotated away. If it
            # is a genuine token of a still-live session, that is a replay and
            # the session ends here, before the usual answer goes back.
            if auth_sessions.handle_possible_replay(raw):
                auth_events.record(AuthEvent.KIND_REFRESH_REPLAY, request=request, reason="blacklisted_token")
                return self._refuse(exc.args[0])
            raise InvalidToken(exc.args[0]) from exc

        user_id = old_refresh[simplejwt_settings.USER_ID_CLAIM]
        # Same reasoning as login: which hospital this token's owner belongs
        # to right now is exactly what this lookup exists to find out.
        with bypass_rls():
            user = User.objects.filter(pk=user_id, is_active=True).first()
        if user is None:
            raise InvalidToken("User no longer exists or is inactive.")

        # A hospital suspended (or rejected, or deactivated) since this token
        # was issued gets no new access token. Before Phase 1 only login asked,
        # so a suspension took up to the refresh token's 7-day life to bite.
        with bypass_rls():
            gate = _tenant_access_error(user)
        if gate is None and staff_deactivated(user):
            # Login refuses a deactivated Staff row; refresh did not, so one
            # deactivated without its sessions ended (the Django admin form)
            # kept minting tokens for ever.
            gate = {"detail": "Account is inactive.", "code": "auth.staff_deactivated"}
        session_id = auth_sessions.session_id_from(old_refresh)
        if gate is not None:
            auth_sessions.lock_sessions(user, [session_id])
            try:
                old_refresh.blacklist()
            except AttributeError, TokenError:
                pass
            if session_id:
                session = AuthSession.objects.filter(pk=session_id, user=user).first()
                if session is not None:
                    auth_sessions.revoke(session, AuthSession.REVOKED_ORG_ACCESS)
            response = Response(gate, status=status.HTTP_403_FORBIDDEN)
            if client_type == AuthSession.CLIENT_WEB:
                response.delete_cookie(REFRESH_COOKIE, **_cookie_attrs())
            return response

        # Review batch 62: the admin IP allow-list held at sign-in and on the
        # console, but a platform admin's refresh token (7 days web, 30 days
        # mobile, rotated) kept minting tokens from any address. Refused, not
        # revoked: back inside the allowed network the session goes on.
        outside = ip_refusal(request, user, where="refresh")
        if outside is not None:
            transaction.set_rollback(False)
            return outside

        # SIMPLE_JWT above hardcodes rotation on, with no env override — so
        # unlike the rest of this file, there is no reusing-the-same-refresh-
        # token path here. Handling one only speculatively, with no way to
        # actually exercise it, is exactly the kind of untested branch worth
        # not carrying.
        refused: str | None = None
        new_refresh: RefreshToken | None = None
        if session_id:
            session = AuthSession.objects.select_for_update().filter(pk=session_id, user=user).first()
            if session is None or session.revoked_at is not None:
                refused = "This session has been signed out. Sign in again."
            elif old_refresh[simplejwt_settings.JTI_CLAIM] != session.current_jti:
                # Genuine, unexpired, not blacklisted -- and still not the
                # current token. Rotation blacklists the old one, so this
                # is the case where that did not happen (or a concurrent
                # refresh raced it). Either way the family is compromised.
                auth_sessions.revoke(session, AuthSession.REVOKED_REPLAY)
                auth_events.record(AuthEvent.KIND_REFRESH_REPLAY, request=request, user=user, reason="not_current")
                refused = "This refresh token was already used, so its session has been signed out."
            elif session.client_type != client_type:
                # A web cookie's token may not be turned into a 30-day
                # mobile one by changing a header, nor the reverse.
                refused = "This token belongs to a different kind of client."
            else:
                try:
                    old_refresh.blacklist()
                except AttributeError:
                    pass
                app_version = request.data.get("app_version") if hasattr(request.data, "get") else ""
                new_refresh = auth_sessions.rotate(session, user, app_version=str(app_version or ""))
        else:
            # A token with no session (review batch 49). Pre-Phase-4 tokens
            # expired long ago and nothing mints one now; accepting it started
            # a session with no two-factor check.
            refused = "Token is invalid"
        if refused is not None or new_refresh is None:
            return self._refuse(refused or "Token is invalid")

        if client_type == AuthSession.CLIENT_MOBILE:
            return Response({"access": str(new_refresh.access_token), "refresh": str(new_refresh)})
        response = Response({"access": str(new_refresh.access_token)})
        _set_refresh_cookie(response, str(new_refresh))
        return response

    def _refuse(self, message: str) -> Response:
        """The same answer as raising ``InvalidToken(message)`` -- built by the
        same handler -- but the revocation this request just wrote is kept:
        the handler marks the request transaction for rollback, and this
        clears the mark (nothing failed in the database; the refusal is ours)."""
        response = self.handle_exception(InvalidToken(message))
        transaction.set_rollback(False)
        return response


class LogoutView(APIView):
    """Blacklist the refresh token, end its session, and clear the cookie.

    Web reads the token from the cookie; mobile (``X-Client-Type: mobile``)
    sends ``{"refresh": ...}``. Either way the session of the access token
    used for this call ends too, so a client that lost its refresh token can
    still sign out properly.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        client_type = auth_sessions.client_type_for(request)
        if client_type == AuthSession.CLIENT_MOBILE:
            raw = request.data.get("refresh") if hasattr(request.data, "get") else None
        else:
            raw = request.COOKIES.get(REFRESH_COOKIE)
        current = auth_sessions.session_id_from(request.auth)
        payload = auth_sessions.decode_signed(raw) if raw and isinstance(raw, str) else None
        # Lock this sign-in's session row(s) before any token is blacklisted:
        # a refresh in flight locks the session first, so logout must queue
        # behind it rather than cross it (a deadlock, 500 on 19 Dec 2026).
        auth_sessions.lock_sessions(request.user, [current, (payload or {}).get(auth_sessions.SESSION_CLAIM)])
        if raw and isinstance(raw, str):
            if client_type == AuthSession.CLIENT_WEB:
                try:
                    RefreshToken(raw).blacklist()  # type: ignore[arg-type]
                except TokenError:
                    pass  # Already invalid — still clear the cookie
            auth_sessions.revoke_by_refresh_token(raw, request.user, AuthSession.REVOKED_LOGOUT)

        if current:
            session = AuthSession.objects.filter(pk=current, user=request.user).first()
            if session is not None:
                auth_sessions.revoke(session, AuthSession.REVOKED_LOGOUT)
        # 22 Dec 2026: ending the session already stops the pushes of the phone
        # it registered; the app may also name its push token (``push_token``),
        # which stops that device even if it was registered under another sign-in.
        push_token = request.data.get("push_token") if hasattr(request.data, "get") else None
        if isinstance(push_token, str) and push_token:
            from momcare_platform.core.notifications.push import deactivate_token  # noqa: PLC0415

            deactivate_token(request.user, push_token)
        auth_events.record(AuthEvent.KIND_SESSION_REVOKED, request=request, user=request.user, reason="logout")

        response = Response({"detail": "Logged out."}, status=status.HTTP_200_OK)
        if client_type == AuthSession.CLIENT_WEB:
            response.delete_cookie(REFRESH_COOKIE, **_cookie_attrs())
        return response


def _own_patient_ids(user) -> dict:
    """The signed-in patient's own ``patient_id`` and current ``pregnancy_id`` (None when
    she has no patient record yet, e.g. a self-registered account awaiting approval, or no
    active pregnancy). Reads only the record linked to this very account."""
    patient = getattr(user, "patient_profile", None)
    pregnancy = patient.current_pregnancy if patient is not None else None
    return {
        "patient_id": str(patient.id) if patient is not None else None,
        "pregnancy_id": str(pregnancy.id) if pregnancy is not None else None,
    }


class MeView(APIView):
    """Return the authenticated user's profile; PATCH changes her preferences.

    Only ``language`` (en/ur) can be changed here (Phase 4). Names, phone and
    address have their own endpoints with their own rules (staff profile, a
    patient's My Profile), and a second way to edit them would be a second
    place to get those rules wrong.
    """

    permission_classes = [IsAuthenticated]

    def patch(self, request):
        serializer = UserPreferencesSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        # Only request.user's own row. An account with no tenant (a woman before
        # enrolment, a family member, a platform admin) cannot see it under RLS.
        with bypass_rls():
            serializer.save()
        return self.get(request)

    def get(self, request):
        if portal_or_none(request.user) is None:
            return Response(ROLE_NOT_SUPPORTED, status=status.HTTP_403_FORBIDDEN)
        data = dict(UserMeSerializer(request.user).data)
        # en / ur (Phase 4), changed with PATCH. Added here rather than to
        # UserMeSerializer so the login response, which the live portal
        # parses, stays exactly as it was.
        data["language"] = request.user.language or "en"
        if user_role_code(request.user) == settings.ROLE_PATIENT:
            # A patient has no patient list to find her own ids in, and every URL she may
            # call (her care plan, her readings...) is built from them. ONLY a patient
            # account gets these two keys: staff, hospital admins and platform admins get
            # exactly the response they always had.
            data.update(_own_patient_ids(request.user))
            # Tells the app, in the one call it already makes on launch, whether to
            # show the profile form or go straight on to choosing a hospital.
            data["profile_complete"] = patient_profile.is_complete(request.user)
            # Phase 16 (design A2): what her hospital has switched on, as her app
            # sees it (the global rollout switch too). Only for her: the staff
            # response stays exactly as it was (the live portal's contract,
            # test_me.py); staff read GET /api/organization/me/features/.
            if request.user.organization_id is not None:
                from momcare_platform.core.organization.features import features_for  # noqa: PLC0415

                data["features"] = features_for(request.user.organization_id, for_app=True)
        return Response(data)


def _revoke_outstanding_refresh_tokens(user) -> None:
    """Sign the account out everywhere.

    A password is changed for two reasons: it was weak, or somebody else has it.
    The second is the one that matters, and leaving existing refresh tokens
    valid would mean the intruder keeps their session for up to a week while the
    owner believes they have just locked the door.

    Best-effort: the blacklist app must be installed for this to do anything,
    and a failure here must not stop the password change itself, which is the
    part the user asked for.
    """
    try:
        from rest_framework_simplejwt.token_blacklist.models import (  # noqa: PLC0415
            OutstandingToken,
        )
    except ImportError:  # pragma: no cover - the app is installed in this project
        return

    for outstanding in OutstandingToken.objects.filter(user=user):
        try:
            # simplejwt's own stubs type this parameter as Token | None, but
            # passing the raw token string is its documented usage.
            RefreshToken(outstanding.token).blacklist()  # type: ignore[arg-type]
        except TokenError:
            # Already blacklisted, or expired. Either way there is nothing to revoke.
            continue


@method_decorator(csrf_exempt, name="dispatch")
class PasswordChangeView(APIView):
    """Change your own password while signed in."""

    permission_classes = [IsAuthenticated]
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        # The current password counts against the account's sign-in failures
        # (review batch 49), before the rest of the form is checked.
        current = request.data.get("current_password") if hasattr(request.data, "get") else None
        checked = password_check.check_own_password(request, current)
        if checked == password_check.LOCKED:
            return password_check.locked_response(request)
        if checked == password_check.WRONG_PASSWORD:
            return Response(
                {"current_password": ["That is not your current password."]}, status=status.HTTP_400_BAD_REQUEST
            )
        serializer = PasswordChangeSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)

        user = request.user
        user.set_password(serializer.validated_data["new_password"])
        # Only request.user's own row: invisible under RLS to an account with no tenant.
        with bypass_rls():
            user.save(update_fields=["password"])

        _revoke_outstanding_refresh_tokens(user)
        auth_sessions.revoke_all(user, AuthSession.REVOKED_PASSWORD)
        auth_events.record(AuthEvent.KIND_PASSWORD_CHANGED, request=request, user=user, reason="changed")

        response = Response(
            {"detail": "Your password has been changed. Please sign in again."},
            status=status.HTTP_200_OK,
        )
        # The refresh cookie in this browser is now blacklisted, so clear it
        # rather than leaving a credential behind that can only fail.
        response.delete_cookie(REFRESH_COOKIE, **_cookie_attrs())
        return response


@method_decorator(csrf_exempt, name="dispatch")
class ForgotPasswordView(APIView):
    """Ask for a reset link by email.

    Always answers the same way, whether or not the address belongs to an
    account. Anything else turns this endpoint into a way to discover who works
    at which hospital — and for a clinical system that list is worth having.
    """

    permission_classes = [AllowAny]
    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]

        # Whose account this is — and so which hospital — is the very thing
        # this lookup exists to discover, same as login.
        with bypass_rls():
            user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user is not None:
            send_reset_link(user)
        auth_events.record(AuthEvent.KIND_PASSWORD_RESET_REQUESTED, request=request, user=user, email=email)

        return Response(
            {
                "detail": (
                    "If that address belongs to a MomCare account, a reset link is "
                    "on its way. Check your spam folder if it does not arrive."
                ),
            },
            status=status.HTTP_200_OK,
        )


@method_decorator(csrf_exempt, name="dispatch")
class ResetPasswordView(APIView):
    """Set a new password using the emailed link."""

    permission_classes = [AllowAny]
    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        # The serializer's own validate() resolves the user from the emailed
        # uid before anyone's hospital is knowable, same as login — and the
        # write below is to that same not-yet-scoped row, so it stays in the
        # same bypass rather than falling out of context between the two.
        with bypass_rls():
            serializer = ResetPasswordSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)

            user = serializer.validated_data["user"]
            # The link is bound to the password it was issued for: re-read under
            # a lock, a second use racing the first validated against the same
            # old password and set a second one.
            if not User.objects.select_for_update().filter(pk=user.pk, password=user.password).exists():
                return Response(
                    {"detail": "This link has already been used. Ask for a new one."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            user.set_password(serializer.validated_data["new_password"])
            # Clears the not-yet-activated flag an invited staff account is
            # created with. This endpoint is where a staff invitation is
            # completed as well as where a forgotten password is reset — both
            # end with the person having chosen a password themselves, which
            # is exactly what the flag tracks.
            user.requires_password_reset = False
            user.save(update_fields=["password", "requires_password_reset"])

        # Whoever forced the reset may already hold a session. Changing the
        # password invalidates the token that produced this link, but not the
        # refresh tokens issued before it.
        _revoke_outstanding_refresh_tokens(user)
        auth_sessions.revoke_all(user, AuthSession.REVOKED_PASSWORD)
        auth_events.record(AuthEvent.KIND_PASSWORD_CHANGED, request=request, user=user, reason="reset_link")

        return Response(
            {"detail": "Your password has been set. You can now sign in."},
            status=status.HTTP_200_OK,
        )


@method_decorator(csrf_exempt, name="dispatch")
class VerifyResetTokenView(APIView):
    """Lets the frontend check a reset link is still valid before showing the
    new-password form, instead of only finding out after the visitor fills it
    in and submits. Purely read-only — never changes the password, never
    revokes sessions. ResetPasswordView remains the only endpoint that
    actually resets anything, and re-validates the token itself regardless of
    what this one said (the link could still expire in the gap between the
    two calls) — this is a UX improvement layered on top, not a second source
    of truth.
    """

    permission_classes = [AllowAny]
    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        with bypass_rls():
            serializer = VerifyResetTokenSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
        return Response({"valid": True}, status=status.HTTP_200_OK)


@method_decorator(csrf_exempt, name="dispatch")
class PatientRegisterView(APIView):
    """A woman signing herself up from the mobile app.

    Creates an account and nothing else — no tokens yet. She has no hospital,
    so there is no Patient record either; that is created only when a
    hospital approves her join request, through the same onboarding a
    walk-in goes through.

    No tokens are issued here on purpose: nothing yet proves she owns the
    email address she typed in. ``PatientRegisterSerializer.create()`` sends
    a one-time code to it (``EmailVerificationCode``); she must confirm it
    at ``VerifyPatientEmailView`` before signing in at all — see that view
    and ``LoginView``'s own docstring for the gate on the other end.

    Open to anyone, and throttled like the other credential endpoints: this
    one creates accounts.
    """

    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    permission_classes = [AllowAny]
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        serializer = PatientRegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()

        return Response(
            {
                "detail": "Almost done — enter the code we emailed you to finish creating your account.",
                "email": user.email,
                # sent | queued | failed: on failed the app offers resend-verification
                # rather than waiting for a code that never left (11 Dec 2026).
                "email_status": serializer.email_outcome.value,
            },
            status=status.HTTP_201_CREATED,
        )


class VerifyPatientEmailView(APIView):
    """The second half of patient self-registration: confirm the code sent
    to her email, and only now receive real sign-in tokens.

    Identified by email + code, not a session — she has no token yet, this
    is what produces her first one. Deliberately the same generic failure
    message for "wrong code", "expired code", "too many attempts" and
    "no such pending account": which one it was is not information worth
    handing to whoever is submitting codes, the same reasoning ``LoginView``
    already applies to a wrong password vs. an unknown email.
    """

    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    permission_classes = [AllowAny]
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        from momcare_platform.core.users.models import EmailVerificationCode

        data = request.data if hasattr(request.data, "get") else {}  # a JSON array body was a 500
        email = str(data.get("email") or "").strip().lower()
        # The app may send the six digits as a number: never a 500, and a code
        # starting with 0 keeps its leading zeros (012345 arrives as 12345).
        raw_code = data.get("code")
        if isinstance(raw_code, int) and not isinstance(raw_code, bool) and 0 <= raw_code < 1_000_000:
            code = f"{raw_code:06d}"
        else:
            code = str(raw_code or "").strip()
        if not email or not code:
            return Response(
                {"detail": "Email and code are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with bypass_rls():
            user = User.objects.filter(
                email__iexact=email,
                is_email_verified=False,
                role__code=settings.ROLE_PATIENT,
                is_active=True,  # a suspended account gets no code and no tokens
            ).first()
            valid = user is not None and EmailVerificationCode.verify(user, code)

            if not valid:
                return Response(
                    {"detail": "That code is invalid, expired, or has been used too many times."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            user.is_email_verified = True
            user.save(update_fields=["is_email_verified", "updated_at"])

        return _signed_in_response(
            request,
            user,
            {"detail": "Email confirmed. Choose a hospital to request care from."},
        )


class ResendPatientVerificationView(APIView):
    """A fresh code, if the first one expired or never arrived.

    Always answers the same way regardless of whether the email matches a
    real pending account — the same enumeration concern as ``ForgotPassword
    View``: confirming "yes, someone started signing up with this address"
    is itself information a stranger should not get from this endpoint.
    """

    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    permission_classes = [AllowAny]
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        from momcare_platform.core.users.models import EmailVerificationCode

        data = request.data if hasattr(request.data, "get") else {}  # a JSON array body was a 500
        email = str(data.get("email") or "").strip().lower()
        if not email:
            return Response({"detail": "Email is required."}, status=status.HTTP_400_BAD_REQUEST)

        with bypass_rls():
            user = User.objects.filter(
                email__iexact=email,
                is_email_verified=False,
                role__code=settings.ROLE_PATIENT,
                is_active=True,  # a suspended account gets no code and no tokens
            ).first()
            if user is not None:
                _, code = EmailVerificationCode.issue(user)
                send_email_otp(user, code)

        return Response({"detail": "If that email has a pending signup, a new code has been sent."})
