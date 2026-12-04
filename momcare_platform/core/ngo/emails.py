"""The NGO application's emails (Phase 10A): one per genuine change.

Received (on submission), review started, more information requested, verified
(with the admin's invitation link), rejected (with the reason), suspended (with
the reason) and reactivated. Document-level decisions send nothing on their own:
"request more information" is the message the applicant reads. All through the
shared best-effort sender (``common/mail.py``: queued when a broker exists,
inline otherwise; never raises).
"""

from __future__ import annotations

from django.conf import settings
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from momcare_platform.core.common.links import mobile_app_link, opens_app
from momcare_platform.core.common.mail import SUPPORT_EMAIL, EmailOutcome, send_template
from momcare_platform.core.ngo.models import BADGE_TEXT, Ngo
from momcare_platform.core.users.passwords import reset_page_url
from momcare_platform.core.users.tokens import invite_lifetime_hours, staff_invite_token_generator


def _first_name(ngo: Ngo) -> str:
    return ngo.rep_name.split(" ")[0] if ngo.rep_name else "there"


def invite_url(user) -> str:
    """The one-time "choose your password" link of an invited NGO member: the
    staff invitation's token (72 h, single use), on the NGO portal's page."""
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    return reset_page_url(user, uid, staff_invite_token_generator.make_token(user))


# Phase 20: every body below is a template in ``common/email_templates.py``
# (the code default, overridable through the content console with approval).


def send_application_received(ngo: Ngo) -> EmailOutcome:
    return send_template(
        "ngo_application_received",
        {
            "first_name": _first_name(ngo),
            "ngo_name": ngo.name,
            "registration_number": ngo.registration_number,
            "support_email": SUPPORT_EMAIL,
        },
        ngo.rep_email,
    )


def send_review_started(ngo: Ngo) -> EmailOutcome:
    return send_template("ngo_review_started", {"first_name": _first_name(ngo), "ngo_name": ngo.name}, ngo.rep_email)


def send_info_requested(ngo: Ngo, message: str) -> EmailOutcome:
    return send_template(
        "ngo_info_requested",
        {
            "first_name": _first_name(ngo),
            "ngo_name": ngo.name,
            "message": message,
            "registration_number": ngo.registration_number,
            "support_email": SUPPORT_EMAIL,
        },
        ngo.rep_email,
    )


def send_verified(ngo: Ngo, admin_user, link: str) -> EmailOutcome:
    return send_template(
        "ngo_verified",
        {
            "first_name": _first_name(ngo),
            "ngo_name": ngo.name,
            "badge": BADGE_TEXT,
            "admin_email": admin_user.email,
            "link": link,
            "link_hours": invite_lifetime_hours(),
        },
        admin_user.email,
    )


def send_rejected(ngo: Ngo, reason: str) -> EmailOutcome:
    return send_template(
        "ngo_rejected",
        {"first_name": _first_name(ngo), "ngo_name": ngo.name, "reason": reason, "support_email": SUPPORT_EMAIL},
        ngo.rep_email,
    )


def send_suspended(ngo: Ngo, reason: str) -> EmailOutcome:
    to = ngo.admin_user.email if ngo.admin_user else ngo.rep_email
    return send_template(
        "ngo_suspended",
        {"first_name": _first_name(ngo), "ngo_name": ngo.name, "reason": reason, "support_email": SUPPORT_EMAIL},
        to,
    )


def send_reactivated(ngo: Ngo, note: str = "") -> EmailOutcome:
    to = ngo.admin_user.email if ngo.admin_user else ngo.rep_email
    return send_template(
        "ngo_reactivated",
        {
            "first_name": _first_name(ngo),
            "ngo_name": ngo.name,
            "note_block": f"\nNote from the platform team:\n{note}\n" if note else "",
            "note": note or "",
        },
        to,
    )


def send_member_invitation(user, ngo: Ngo) -> EmailOutcome:
    """An NGO admin invited a coordinator (or another admin): the same
    passwordless pattern as hospital staff -- nobody but the member ever knows
    the password.

    Phase 21: a field worker's account is app-only (``opens_app``), so its
    invitation opens the field app, with the NGO reset page kept underneath for
    a mail client that will not open the app's link (the password-reset
    pattern). Same one-time token either way."""
    if opens_app(user):
        return _send_field_worker_invitation(user, ngo)
    return send_template(
        "ngo_member_invitation",
        {
            "first_name": user.first_name or "there",
            "ngo_name": ngo.name,
            "role_name": user.role.name if user.role else "member",
            "link": invite_url(user),
            "link_hours": invite_lifetime_hours(),
            "email": user.email,
            "support_email": SUPPORT_EMAIL,
        },
        user.email,
    )


def _send_field_worker_invitation(user, ngo: Ngo) -> EmailOutcome:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = staff_invite_token_generator.make_token(user)
    web = reset_page_url(user, uid, token)
    app = mobile_app_link("reset-password", uid=uid, token=token)
    if app:
        links = (
            "Open this link on your phone to choose it in the MomCare field app:\n\n"
            f"{app}\n\n"
            "If that link does not open the app, use this one instead:\n\n"
            f"{web}\n\n"
        )
    else:
        links = f"Open the link below to choose it:\n\n{web}\n\n"
    return send_template(
        "ngo_field_worker_invitation",
        {
            "first_name": user.first_name or "there",
            "ngo_name": ngo.name,
            "links": links,
            "link_hours": invite_lifetime_hours(),
            "email": user.email,
            "support_email": SUPPORT_EMAIL,
        },
        user.email,
    )


def invite_hours() -> int:
    return settings.STAFF_INVITE_TIMEOUT // 3600
