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

from momcare_platform.core.common.links import mobile_app_link
from momcare_platform.core.common.mail import EmailOutcome, send_password_reset


def send_reset_link(user) -> EmailOutcome:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    # A patient has no web portal: her link opens the app (Phase 4), with the
    # web page kept as a fallback for a mail client that will not open a
    # custom-scheme link. Staff keep the web link only.
    app_url = (
        mobile_app_link("reset-password", uid=uid, token=token) if user.role_code == settings.ROLE_PATIENT else None
    )
    return send_password_reset(
        user,
        f"{settings.FRONTEND_URL.rstrip('/')}/reset-password/{uid}/{token}",
        app_url=app_url,
    )
