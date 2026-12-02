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

from momcare_platform.core.common.mail import SUPPORT_EMAIL, EmailOutcome, _send
from momcare_platform.core.ngo.models import BADGE_TEXT, Ngo
from momcare_platform.core.users.passwords import reset_page_url
from momcare_platform.core.users.tokens import invite_lifetime_hours, staff_invite_token_generator

SIGN_OFF = "— The MomCare team"


def _hello(ngo: Ngo) -> str:
    return f"Hello {ngo.rep_name.split(' ')[0] if ngo.rep_name else 'there'},\n\n"


def invite_url(user) -> str:
    """The one-time "choose your password" link of an invited NGO member: the
    staff invitation's token (72 h, single use), on the NGO portal's page."""
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    return reset_page_url(user, uid, staff_invite_token_generator.make_token(user))


def send_application_received(ngo: Ngo) -> EmailOutcome:
    return _send(
        subject=f"MomCare: we received the application for {ngo.name}",
        body=(
            f"{_hello(ngo)}"
            f"Thank you for applying to join MomCare's band programme as {ngo.name}.\n\n"
            "What happens next: the MomCare team checks your registration certificate and "
            "authorisation letter against the issuing authority by hand. We will email this "
            "address when the review starts, if we need anything else, and when it is decided.\n\n"
            f"Registration number on the application: {ngo.registration_number}\n\n"
            f"If any detail is wrong, reply to {SUPPORT_EMAIL}.\n\n{SIGN_OFF}"
        ),
        to=ngo.rep_email,
    )


def send_review_started(ngo: Ngo) -> EmailOutcome:
    return _send(
        subject=f"MomCare: the review of {ngo.name} has started",
        body=(
            f"{_hello(ngo)}"
            f"A member of the MomCare team has started reviewing the application for {ngo.name}. "
            "No action is needed from you unless we ask for more information.\n\n"
            f"{SIGN_OFF}"
        ),
        to=ngo.rep_email,
    )


def send_info_requested(ngo: Ngo, message: str) -> EmailOutcome:
    return _send(
        subject=f"MomCare: more information needed for {ngo.name}",
        body=(
            f"{_hello(ngo)}"
            f"To finish reviewing the application for {ngo.name}, the MomCare team needs the "
            "following:\n\n"
            f"{message}\n\n"
            f"Please reply to {SUPPORT_EMAIL} with the information or documents, quoting "
            f"registration number {ngo.registration_number}.\n\n{SIGN_OFF}"
        ),
        to=ngo.rep_email,
    )


def send_verified(ngo: Ngo, admin_user, link: str) -> EmailOutcome:
    return _send(
        subject=f"MomCare: {ngo.name} is now {BADGE_TEXT}",
        body=(
            f"{_hello(ngo)}"
            f"{ngo.name} has been verified and now shows the badge “{BADGE_TEXT}”. "
            "(MomCare checked your documents by hand; this is not a government verification.)\n\n"
            f"An NGO administrator account has been created for you ({admin_user.email}). "
            "Choose your own password here to sign in to the NGO portal:\n\n"
            f"{link}\n\n"
            f"The link works once and expires after {invite_lifetime_hours()} hours. If it has "
            'expired, use "Forgot password" on the NGO sign-in page with this address.\n\n'
            f"{SIGN_OFF}"
        ),
        to=admin_user.email,
    )


def send_rejected(ngo: Ngo, reason: str) -> EmailOutcome:
    return _send(
        subject=f"MomCare: the application for {ngo.name} was not approved",
        body=(
            f"{_hello(ngo)}"
            f"After review, the application for {ngo.name} was not approved.\n\n"
            f"Reason given:\n{reason}\n\n"
            "You are welcome to apply again with updated details and documents. "
            f"Questions: {SUPPORT_EMAIL}.\n\n{SIGN_OFF}"
        ),
        to=ngo.rep_email,
    )


def send_suspended(ngo: Ngo, reason: str) -> EmailOutcome:
    to = ngo.admin_user.email if ngo.admin_user else ngo.rep_email
    return _send(
        subject=f"MomCare: access for {ngo.name} has been suspended",
        body=(
            f"{_hello(ngo)}"
            f"Access to the MomCare NGO portal for {ngo.name} has been suspended by the platform "
            "team. Nobody at the NGO can sign in until it is restored.\n\n"
            f"Reason given:\n{reason}\n\n"
            "Band and loan records are kept unchanged while access is suspended.\n\n"
            f"To resolve this, contact {SUPPORT_EMAIL}.\n\n{SIGN_OFF}"
        ),
        to=to,
    )


def send_reactivated(ngo: Ngo, note: str = "") -> EmailOutcome:
    to = ngo.admin_user.email if ngo.admin_user else ngo.rep_email
    extra = f"\nNote from the platform team:\n{note}\n" if note else ""
    return _send(
        subject=f"MomCare: access for {ngo.name} has been restored",
        body=(
            f"{_hello(ngo)}"
            f"The suspension of {ngo.name} has been lifted; your team can sign in again.\n"
            f"{extra}\n{SIGN_OFF}"
        ),
        to=to,
    )


def send_member_invitation(user, ngo: Ngo) -> EmailOutcome:
    """An NGO admin invited a coordinator (or another admin): the same
    passwordless pattern as hospital staff -- nobody but the member ever knows
    the password."""
    role = user.role.name if user.role else "member"
    return _send(
        subject=f"Activate your MomCare account for {ngo.name}",
        body=(
            f"Hello {user.first_name or 'there'},\n\n"
            f"An account has been created for you on the MomCare NGO portal, for {ngo.name}, as {role}.\n\n"
            "To finish setting it up, choose your own password here:\n\n"
            f"{invite_url(user)}\n\n"
            f"The link can only be used once, and expires after {invite_lifetime_hours()} hours. If it has "
            'expired, use "Forgot password" on the NGO sign-in page with this address '
            f"({user.email}).\n\n"
            "Nobody at MomCare or your NGO can see your password once you set it.\n\n"
            f"If you were not expecting this account, contact {SUPPORT_EMAIL}.\n\n{SIGN_OFF}"
        ),
        to=user.email,
    )


def invite_hours() -> int:
    return settings.STAFF_INVITE_TIMEOUT // 3600
