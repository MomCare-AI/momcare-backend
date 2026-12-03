"""Sending a password-reset link -- the one way anybody's password changes
without them typing the old one.

Shared by "Forgot password" and the platform admin's "force a password reset"
(Phase 9). Neither ever sets or sees a password: the link lets the account's
owner choose one (AGENTS.md: never set someone else's password).
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from momcare_platform.core.common.links import mobile_app_link, opens_app
from momcare_platform.core.common.mail import EmailOutcome, send_password_reset


def send_reset_link(user) -> EmailOutcome:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    # An app-only account (a patient; since Phase 16 also a family member or
    # an NGO field worker) has no web portal: the link opens the app, with the
    # web page kept as a fallback for a mail client that will not open a
    # custom-scheme link. Staff keep the web link only.
    app_url = mobile_app_link("reset-password", uid=uid, token=token) if opens_app(user) else None
    return send_password_reset(user, reset_page_url(user, uid, token), app_url=app_url)


def reset_page_url(user, uid: str, token: str) -> str:
    """The web page that sets a password. NGO users have their own page in
    the NGO portal (``/reset-password/ngo/<uid>/<token>``, Phase 10A); every
    other account uses the hospital portal's. Both post to the same API."""
    from momcare_platform.core.common.permissions import NGO_TENANT_ROLE_CODES  # noqa: PLC0415

    base = settings.FRONTEND_URL.rstrip("/")
    # Anyone of an NGO's people (a field worker too, as the app's fallback page).
    if user.role_code in NGO_TENANT_ROLE_CODES:
        return f"{base}/reset-password/ngo/{uid}/{token}"
    return f"{base}/reset-password/{uid}/{token}"
