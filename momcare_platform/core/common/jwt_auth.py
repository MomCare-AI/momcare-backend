"""JWT authentication that already knows the tenant when it matters.

Row Level Security needs ``app.current_org_id`` set before the very first
protected-table query of a request — which, for an authenticated API call,
is the query that resolves *who* the token belongs to. Stock SimpleJWT looks
the user up first and would only learn their organization afterwards, which
is exactly backwards for RLS: that lookup itself would come back empty.

The fix: the hospital is already known the moment the token was issued, so
it travels *in* the token as a claim, covered by the same signature check
that already protects the user id. Setting the RLS context from that claim
before ``get_user()`` runs means the identity lookup — and everything after
it in the same request, since ``ATOMIC_REQUESTS`` keeps one request in one
transaction — is already correctly scoped.

A platform admin has no organization (``organization_id`` is null on their
own row), so no claim value could ever satisfy a tenant-scoped policy for
them — their identity lookup is bypassed instead, same reasoning as login.
They are not expected to drive this API day-to-day (see MyOrganizationView);
Django admin is their surface, and it carries its own bypass already
(``AdminRLSBypassMiddleware``).
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.tokens import RefreshToken

from momcare_platform.core.common.rls import bypass_rls, set_current_ngo, set_current_organization

ORG_CLAIM = "org_id"
# Phase 10A: the NGO an NGO user belongs to. Mutually exclusive with org_id (an
# NGO user has no hospital); sets app.current_ngo_id instead, so every hospital
# table stays fail-closed for the whole request.
NGO_CLAIM = "ngo_id"
# The sign-in session (refresh-token family) a token belongs to (Phase 4). See
# core/users/sessions.py. Copied from the refresh token onto every access token
# it mints, so a revoked session's access tokens stop working too.
SESSION_CLAIM = "sid"


class TenantAwareJWTAuthentication(JWTAuthentication):
    def get_user(self, validated_token):
        org_id = validated_token.get(ORG_CLAIM)
        ngo_id = validated_token.get(NGO_CLAIM)
        if ngo_id and not org_id:
            return self._get_ngo_user(validated_token, ngo_id)
        if org_id:
            set_current_organization(org_id)
            user = super().get_user(validated_token)
        else:
            with bypass_rls():
                return super().get_user(validated_token)

        # The hospital's status, on every request (Phase 1). A suspended,
        # rejected or deactivated hospital is locked out on its next call, not
        # when its staff's refresh tokens eventually expire. Cached briefly; see
        # organization/access.py. 401, so a client's normal "refresh, else
        # sign out" handling ends the session -- the refresh is refused too.
        from momcare_platform.core.organization.access import access_error_for_organization_id  # noqa: PLC0415

        error = access_error_for_organization_id(org_id)
        if error is not None:
            raise AuthenticationFailed({**error, "code": "organization_access_denied"})
        return user

    def _get_ngo_user(self, validated_token, ngo_id):
        """An NGO user: only the NGO variable is set, never the hospital one.
        The identity lookup itself runs under it (``users_user``'s policy
        admits the NGO's own members), and the NGO's status is checked on every
        request like a hospital's, so a suspension locks its members out on
        their next call."""
        set_current_ngo(ngo_id)
        user = super().get_user(validated_token)
        if str(getattr(user, "ngo_id", "") or "") != str(ngo_id):
            # Moved to another NGO (or removed from one) since the token was
            # issued: the token no longer describes this account.
            raise AuthenticationFailed(
                {"detail": "This account's NGO has changed. Sign in again.", "code": "ngo_changed"}
            )

        from momcare_platform.core.ngo.access import access_error_for_ngo_id  # noqa: PLC0415

        error = access_error_for_ngo_id(ngo_id)
        if error is not None:
            raise AuthenticationFailed({**error, "code": "ngo_access_denied"})
        return user

    def authenticate(self, request):
        result = super().authenticate(request)
        if result is None:
            return None
        _user, validated_token = result
        # A signed-out session's access tokens die with it (Phase 4): "sign out
        # everywhere" that left a stolen access token working for its last hour
        # would not be what it says. One primary-key read per request, against
        # a table with no RLS (see AuthSession). A token minted before sessions
        # existed carries no claim and is left to expire on its own.
        session_id = validated_token.get(SESSION_CLAIM)
        if session_id:
            from django.apps import apps  # noqa: PLC0415

            auth_session = apps.get_model("users", "AuthSession")
            # Fail closed: no such session (or a malformed id) is treated as revoked.
            rows = (
                list(auth_session.objects.filter(pk=session_id).values_list("revoked_at", flat=True)[:1])
                if _is_uuid(session_id)
                else []
            )
            if not rows or rows[0] is not None:
                raise AuthenticationFailed(
                    {"detail": "This session has been signed out. Sign in again.", "code": "session_revoked"},
                )
        return result


def _is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def issue_tokens_for(user, *, session_id=None, lifetime: timedelta | None = None) -> RefreshToken:
    """The one place a refresh/access pair is minted, so the org claim is
    never something a caller remembers to add — it is simply part of issuing
    a token at all.

    ``session_id`` stamps the sign-in session (Phase 4) and ``lifetime``
    overrides the refresh token's default 7 days (the mobile app's 30). Both
    are set by core/users/sessions.py, which is the only caller that passes
    them."""
    refresh = RefreshToken.for_user(user)
    if user.organization_id:
        refresh[ORG_CLAIM] = str(user.organization_id)
    elif getattr(user, "ngo_id", None):
        refresh[NGO_CLAIM] = str(user.ngo_id)
    if session_id is not None:
        refresh[SESSION_CLAIM] = str(session_id)
    if lifetime is not None:
        refresh.set_exp(lifetime=lifetime)
    return refresh
