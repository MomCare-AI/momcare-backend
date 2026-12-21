"""Sign-in sessions: one per refresh-token family (Phase 4, proposal P6).

Every login (web or mobile) starts an ``AuthSession``. The session's id rides
in every token as the ``sid`` claim; ``current_jti`` is the only refresh token
of the family still allowed to refresh. Rotating replaces it. Presenting any
*other* signed, unexpired refresh token of the family is a replay
(RFC 9700 section 4.14.2): somebody holds a copy of a token that was already
exchanged, and the server cannot tell whether that is the owner or a thief --
so the whole session ends, and both have to sign in again.

Delivery (cookie or body) is decided by the request; it never changes what an
account may do. See ``client_type_for``.

The simplejwt blacklist stays the mechanism that refuses a token: revoking a
session blacklists its live refresh token, and the per-request check in
``TenantAwareJWTAuthentication`` refuses the session's access tokens.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework_simplejwt.exceptions import TokenBackendError, TokenError
from rest_framework_simplejwt.settings import api_settings as simplejwt_settings
from rest_framework_simplejwt.state import token_backend
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from momcare_platform.core.common.jwt_auth import SESSION_CLAIM, issue_tokens_for
from momcare_platform.core.users.models import AuthSession

logger = logging.getLogger(__name__)

CLIENT_TYPE_HEADER = "X-Client-Type"


def client_type_for(request) -> str:
    """``mobile`` when the request says so in ``X-Client-Type``, else ``web``.

    Only the *delivery* of tokens follows this (cookie or body). Permissions
    never read it: the account's role decides what it may do, whichever way
    its tokens travel."""
    value = (request.headers.get(CLIENT_TYPE_HEADER) or "").strip().lower()
    return AuthSession.CLIENT_MOBILE if value == AuthSession.CLIENT_MOBILE else AuthSession.CLIENT_WEB


def refresh_lifetime(client_type: str):
    if client_type == AuthSession.CLIENT_MOBILE:
        return settings.MOBILE_REFRESH_TOKEN_LIFETIME
    return simplejwt_settings.REFRESH_TOKEN_LIFETIME


def _clean(value, max_length: int) -> str:
    return str(value or "").strip()[:max_length]


def device_info(request, client_type: str) -> dict:
    """What the client told us about itself. Optional and free text, so only
    trimmed and cut to length; it is shown back to the same user and nothing
    decides anything on it."""
    data = request.data if hasattr(request, "data") else {}
    platform = _clean(data.get("platform"), 10).lower() if hasattr(data, "get") else ""
    valid_platforms = {choice for choice, _ in AuthSession.PLATFORM_CHOICES}
    if client_type == AuthSession.CLIENT_WEB:
        platform = AuthSession.PLATFORM_WEB
    elif platform not in valid_platforms:
        platform = AuthSession.PLATFORM_OTHER if platform else ""
    return {
        "device_name": _clean(data.get("device_name"), 100) if hasattr(data, "get") else "",
        "platform": platform,
        "app_version": _clean(data.get("app_version"), 20) if hasattr(data, "get") else "",
        "user_agent": _clean(request.headers.get("User-Agent"), 255),
    }


def _issue(user, session: AuthSession) -> RefreshToken:
    """Mint the family's next refresh token and make it the current one."""
    lifetime = refresh_lifetime(session.client_type)
    refresh = issue_tokens_for(user, session_id=session.pk, lifetime=lifetime)
    jti = refresh[simplejwt_settings.JTI_CLAIM]
    expires_at = timezone.now() + lifetime
    # simplejwt recorded the token as outstanding with the default lifetime
    # before ``lifetime`` was applied; keep its record honest so
    # ``flushexpiredtokens`` does not drop a mobile token while it is still valid.
    OutstandingToken.objects.filter(jti=jti).update(expires_at=expires_at, token=str(refresh))
    session.current_jti = jti
    session.expires_at = expires_at
    session.last_used_at = timezone.now()
    return refresh


def start_session(user, request, client_type: str, *, mfa_verified: bool = False) -> tuple[AuthSession, RefreshToken]:
    """A fresh sign-in (login, verify email, or a pre-sessions token's first refresh).
    ``mfa_verified`` when the sign-in passed a second factor (Phase 9)."""
    session = AuthSession(
        user=user, client_type=client_type, mfa_verified=mfa_verified, **device_info(request, client_type)
    )
    session.current_jti = ""
    session.expires_at = timezone.now()
    session.save()
    refresh = _issue(user, session)
    session.save(update_fields=["current_jti", "expires_at", "last_used_at"])
    return session, refresh


def rotate(session: AuthSession, user, *, app_version: str = "") -> RefreshToken:
    """Exchange the session's current refresh token for the next one."""
    refresh = _issue(user, session)
    session.rotation_count += 1
    fields = ["current_jti", "expires_at", "last_used_at", "rotation_count"]
    if app_version:
        session.app_version = app_version[:20]
        fields.append("app_version")
    session.save(update_fields=fields)
    return refresh


def _blacklist_jti(jti: str) -> None:
    outstanding = OutstandingToken.objects.filter(jti=jti).first()
    if outstanding is not None:
        BlacklistedToken.objects.get_or_create(token=outstanding)


def lock_sessions(user, session_ids) -> None:
    """Take the row locks of ``user``'s sessions, in one fixed (id) order,
    BEFORE any refresh token is blacklisted.

    Token refresh locks the session row first and then blacklists the old
    token; logout used to blacklist first and then update the session. Run at
    the same instant they each waited for what the other held, and Postgres
    killed one with "deadlock detected" (a 500 on logout, 19 Dec 2026). Every
    path that touches both now locks the session first, so they queue."""
    ids = sorted({str(value) for value in session_ids if value})
    if ids:
        list(AuthSession.objects.select_for_update().filter(pk__in=ids, user=user).order_by("pk"))


def revoke(session: AuthSession, reason: str) -> bool:
    """End a session: blacklist its live refresh token and mark it revoked.
    Returns False when it was already revoked (nothing changes then)."""
    if session.revoked_at is not None:
        return False
    if session.current_jti:
        _blacklist_jti(session.current_jti)
    session.revoked_at = timezone.now()
    session.revoked_reason = reason
    session.save(update_fields=["revoked_at", "revoked_reason"])
    # 22 Dec 2026: the phone this sign-in registered stops receiving pushes.
    _push().deactivate_for_session(session.pk)
    return True


def _push():
    from momcare_platform.core.notifications import push  # noqa: PLC0415 - avoids an import cycle

    return push


def revoke_all(user, reason: str, *, except_session_id=None) -> int:
    """Sign the user out of every session (optionally keeping one). Returns how many ended."""
    sessions = AuthSession.objects.filter(user=user, revoked_at__isnull=True)
    if except_session_id is not None:
        sessions = sessions.exclude(pk=except_session_id)
    count = 0
    for session in sessions:
        count += int(revoke(session, reason))
    if except_session_id is None:
        # Signed out everywhere (password change or reset, "sign out
        # everywhere", account closure, suspension): no device of the account
        # keeps receiving pushes, including one registered before sessions.
        _push().deactivate_for_user(user)
    return count


def session_id_from(token) -> str | None:
    """The ``sid`` claim of a validated token (refresh or access), if any."""
    try:
        value = token.get(SESSION_CLAIM)
    except AttributeError:
        return None
    return str(value) if value else None


def decode_signed(raw: str) -> dict | None:
    """The payload of a refresh token whose signature and expiry check out,
    ignoring the blacklist -- so that a replayed (blacklisted) token can still
    be traced to its session. None for anything that is not a genuine,
    unexpired refresh token of ours."""
    try:
        # simplejwt's stubs type this as Token; a raw token string is its documented input.
        payload = token_backend.decode(raw, verify=True)  # type: ignore[arg-type]
    except TokenBackendError, TypeError, ValueError:
        return None
    if payload.get(simplejwt_settings.TOKEN_TYPE_CLAIM) != "refresh":
        return None
    return payload


def handle_possible_replay(raw: str) -> bool:
    """Called when a refresh token was refused (blacklisted, typically). If it
    is a genuine token of a live session but not that session's current one,
    it has been replayed: end the session. Returns True when it did.

    Commits on its own -- the caller is about to answer with an error, and the
    revocation must not be rolled back with it."""
    payload = decode_signed(raw)
    if payload is None:
        return False
    session_id = payload.get(SESSION_CLAIM)
    if not session_id:
        return False
    with transaction.atomic():
        session = AuthSession.objects.select_for_update().filter(pk=session_id).first()
        if session is None or session.revoked_at is not None:
            return False
        if payload.get(simplejwt_settings.JTI_CLAIM) == session.current_jti:
            return False
        revoke(session, AuthSession.REVOKED_REPLAY)
    # The user id only: enough to investigate, no personal data in the log.
    logger.warning("Refresh token replayed; session %s of user %s revoked", session.pk, session.user_id)
    return True


def revoke_by_refresh_token(raw: str, user, reason: str) -> None:
    """Logout: end the session the given refresh token belongs to, and
    blacklist the token itself. Only the caller's own sessions are touched;
    anything else (a token of another account, a forged or expired one) is
    ignored, the same as an already-invalid token always was."""
    payload = decode_signed(raw)
    if payload is None or str(payload.get(simplejwt_settings.USER_ID_CLAIM)) != str(user.pk):
        return
    session_id = payload.get(SESSION_CLAIM)
    lock_sessions(user, [session_id])
    try:
        RefreshToken(raw).blacklist()  # type: ignore[arg-type]
    except TokenError:
        pass
    if session_id:
        session = AuthSession.objects.filter(pk=session_id, user=user).first()
        if session is not None:
            revoke(session, reason)


def end_all(user, reason: str) -> int:
    """Sign ``user`` out of everything: every session, and every refresh token
    still outstanding (including any minted before sessions existed). Used by
    the platform admin's "revoke sessions", "suspend" and "force password
    reset" (Phase 9). Returns how many sessions ended."""
    ended = revoke_all(user, reason)
    for outstanding in OutstandingToken.objects.filter(user=user, blacklistedtoken__isnull=True):
        BlacklistedToken.objects.get_or_create(token=outstanding)
    return ended
