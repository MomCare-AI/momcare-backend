"""Transactional email.

Every send here is **best-effort**: a mail server being down must never fail a
registration or roll back an approval. Failures are logged, not raised.

Plain text by design — these are short operational notices, they must survive
any client, and a hospital admin on a slow connection should not be waiting on
an HTML template.

**Where it is sent from (Phase 2).** With a broker configured, each message is
rendered here, in the request, and handed to the ``email`` queue after the
request's transaction commits; a worker delivers it (retrying a few times with
back-off). Without one it is sent inline, as before. Every ``send_*`` function
returns an :class:`EmailOutcome`: ``sent`` (the mail server accepted it),
``queued`` (handed to the email queue, not yet delivered) or ``failed``. It is
truthy for sent *and* queued, so ``email_sent`` in an API response means "it
left the request successfully", and ``email_status`` says which of the two.

The rendered body -- which can hold a one-time code or a reset link -- sits in
Redis only until a worker takes it; task results are not stored
(``CELERY_TASK_IGNORE_RESULT``), so it is not kept there afterwards.
"""

from __future__ import annotations

import logging
from enum import StrEnum

from django.conf import settings
from django.core.mail import send_mail

from momcare_platform.core.common.links import mobile_app_link

logger = logging.getLogger(__name__)

# From settings, not hardcoded. It was momcare.pk — a domain this project does
# not own — so every email invited people to write to an address that bounces.
SUPPORT_EMAIL = settings.SUPPORT_EMAIL


class EmailOutcome(StrEnum):
    SENT = "sent"
    QUEUED = "queued"
    FAILED = "failed"

    def __bool__(self) -> bool:
        # Callers that only ask "did it go?" keep working: sent and queued
        # both mean the request did its part.
        return self is not EmailOutcome.FAILED


# Backends that never reach a real inbox: console output, the test outbox, a
# file, or nothing at all. Outside production, alert emails are allowed to go to
# these without a test inbox (Phase 7, P1); a real backend needs one.
NON_DELIVERING_BACKENDS = (
    "django.core.mail.backends.console.EmailBackend",
    "django.core.mail.backends.locmem.EmailBackend",
    "django.core.mail.backends.filebased.EmailBackend",
    "django.core.mail.backends.dummy.EmailBackend",
)


def test_inbox() -> str:
    """The one address every email goes to instead of its recipient, or ""."""
    return (getattr(settings, "MOMCARE_TEST_INBOX", "") or "").strip()


def backend_delivers() -> bool:
    return settings.EMAIL_BACKEND not in NON_DELIVERING_BACKENDS


def redirected(to: str, body: str) -> tuple[str, str]:
    """Proposal P1: outside production (and in production only when the
    variable is set) every email goes to the test inbox, never to the person it
    names. The body says who it was for, so whoever reads the test inbox can
    tell the messages apart."""
    inbox = test_inbox()
    if not inbox or inbox.lower() == (to or "").lower():
        return to, body
    return inbox, f"[MomCare test inbox: this email was addressed to {to}]\n\n{body}"


def deliver_now(subject: str, body: str, to: str, *, redirect: bool = True) -> None:
    """Hand one message to the mail backend. Raises on failure (the worker
    retries on that); request code goes through :func:`_send` instead.

    ``redirect=False`` only for a caller that already applied
    :func:`redirected` itself (the email outbox records where it went)."""
    if redirect:
        to, body = redirected(to, body)
    send_mail(
        subject=subject,
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[to],
        fail_silently=False,
    )


def _send_inline(subject: str, body: str, to: str) -> EmailOutcome:
    try:
        deliver_now(subject, body, to)
    except Exception:  # noqa: BLE001 - mail must never break the caller
        # The subject only: the address is personal data and logs are not the
        # place for it.
        logger.exception("Failed to send %r", subject)
        return EmailOutcome.FAILED
    return EmailOutcome.SENT


def _send(subject: str, body: str, to: str) -> EmailOutcome:
    """Send (or queue) one message. Never raises."""
    if not to:
        return EmailOutcome.FAILED
    from momcare_platform.core.common.tasks import background_jobs_enabled, enqueue, send_email_task  # noqa: PLC0415

    if not background_jobs_enabled():
        return _send_inline(subject, body, to)
    enqueue(send_email_task, subject, body, to)
    return EmailOutcome.QUEUED


def send_application_received(user, organization) -> EmailOutcome:
    """Confirms the application landed, and sets expectations about the wait.

    Also serves as a reachability check: if this never arrives, the applicant
    knows to correct their address before the approval notice is sent to it.

    Echoes back exactly what was submitted (address, phone, org email) —
    deliberately, so a typo made in the registration form is visible to the
    applicant in writing, not discovered later when the wrong number gets
    called during review. No timeframe is promised for the decision, and no
    tracking id/status-check exists here on purpose: a status check already
    exists for free (trying to sign in returns the current review state),
    and a second, unauthenticated one would be a real, if small,
    information-disclosure surface for no real gain over that.
    """
    address_line = organization.address_line1
    if organization.address_line2:
        address_line += f", {organization.address_line2}"
    address = (
        f"{address_line}\n{organization.city}, {organization.state} {organization.postal_code}\n{organization.country}"
    )

    return _send(
        subject=f"MomCare: we received your application for {organization.name}",
        body=(
            f"Hello {user.first_name or 'there'},\n\n"
            f"Thank you for registering {organization.name} on MomCare.\n\n"
            "What you submitted\n"
            "-------------------\n"
            f"Organization: {organization.name}\n"
            f"Address: {address}\n"
            f"Organization phone: {organization.phone}\n"
            f"Organization email: {organization.email}\n"
            f"Sign-in email: {user.email}\n\n"
            "What happens next\n"
            "-----------------\n"
            "A platform administrator will verify your hospital before granting access.\n\n"
            "You will not be able to sign in until that review is complete. We will "
            "email you as soon as a decision is made.\n\n"
            f"If any of the details above are wrong, or if you did not register this "
            f"hospital, please contact {SUPPORT_EMAIL}.\n\n"
            "— The MomCare team"
        ),
        to=user.email,
    )


def send_application_approved(user, organization) -> EmailOutcome:
    return _send(
        subject=f"MomCare: {organization.name} has been approved",
        body=(
            f"Hello {user.first_name or 'there'},\n\n"
            f"{organization.name} has been approved. You can now sign in with "
            f"{user.email} and begin onboarding your clinical team.\n\n"
            "Doctors, nurses and care managers do not register themselves — you onboard "
            "them from Doctors & Staff, and each new account's sign-in details are "
            "emailed to them directly.\n\n"
            "— The MomCare team"
        ),
        to=user.email,
    )


def send_application_rejected(user, organization, note: str = "") -> EmailOutcome:
    reason = f"\nReviewer's note:\n{note}\n" if note else ""
    return _send(
        subject=f"MomCare: application for {organization.name} was not approved",
        body=(
            f"Hello {user.first_name or 'there'},\n\n"
            f"After review, the application for {organization.name} has not been approved, "
            "so sign-in remains unavailable.\n"
            f"{reason}\n"
            f"If you believe this is a mistake, reply to {SUPPORT_EMAIL} with your licence "
            "details and we will look again.\n\n"
            "— The MomCare team"
        ),
        to=user.email,
    )


def send_hospital_suspended(user, organization, note: str = "") -> EmailOutcome:
    """Phase 9: a suspension used to send nothing, so a hospital found out at
    the sign-in screen, mid-shift, with no reason given. The reason is
    required for a suspension (``organization/review.py``) and is quoted."""
    reason = f"\nReason given:\n{note}\n" if note else ""
    return _send(
        subject=f"MomCare: access for {organization.name} has been suspended",
        body=(
            f"Hello {user.first_name or 'there'},\n\n"
            f"Access to MomCare for {organization.name} has been suspended by the platform "
            "team. Nobody at the hospital can sign in until it is restored.\n"
            f"{reason}\n"
            "Patient records are kept unchanged while access is suspended.\n\n"
            f"To resolve this, contact {SUPPORT_EMAIL}.\n\n"
            "— The MomCare team"
        ),
        to=user.email,
    )


def send_hospital_reactivated(user, organization, note: str = "") -> EmailOutcome:
    """The suspension was lifted. Not the approval email: that one tells a new
    hospital to start onboarding staff, which this hospital already did."""
    extra = f"\nNote from the platform team:\n{note}\n" if note else ""
    return _send(
        subject=f"MomCare: access for {organization.name} has been restored",
        body=(
            f"Hello {user.first_name or 'there'},\n\n"
            f"The suspension of {organization.name} has been lifted. You and your team can "
            "sign in to MomCare again.\n"
            f"{extra}\n"
            f"If you have any questions, contact {SUPPORT_EMAIL}.\n\n"
            "— The MomCare team"
        ),
        to=user.email,
    )


def _invite_hours() -> int:
    from momcare_platform.core.users.tokens import invite_lifetime_hours  # noqa: PLC0415

    return invite_lifetime_hours()


def send_staff_invitation(user, invite_url: str, organization) -> EmailOutcome:
    """The invitation that activates a newly-created staff account.

    Carries a one-time LINK, never a password. The account already exists —
    role and locations are assigned — but its password is unusable, so it
    cannot be signed into until the person follows this link and chooses one
    themselves.

    That is the point: nobody, including the hospital admin who created the
    account, ever knows the password. A plain-text password would sit in an
    inbox indefinitely and would mean an admin could sign in as a clinician —
    which would make "this nurse acknowledged the alert" unprovable.

    The link stops working once used: Django's token generator derives the
    token partly from the current password hash, so setting a password
    invalidates it.
    """
    return _send(
        subject=f"Activate your MomCare account for {organization.name}",
        body=(
            f"Hello {user.first_name or 'there'},\n\n"
            f"An account has been created for you on MomCare, for {organization.name}, "
            f"as {user.role.name}.\n\n"
            "To finish setting it up, choose your own password here:\n\n"
            f"{invite_url}\n\n"
            f"The link can only be used once, and expires after {_invite_hours()} hours. If it has "
            'expired by the time you get to it, use "Forgot password" on the sign-in '
            f"screen with this address ({user.email}) and you will be sent a fresh one.\n\n"
            "Nobody at MomCare — including your hospital administrator — can see your "
            "password once you set it.\n\n"
            f"If you were not expecting this account, contact {SUPPORT_EMAIL}.\n\n"
            "— The MomCare team"
        ),
        to=user.email,
    )


def send_password_reset(user, reset_url: str, app_url: str | None = None) -> EmailOutcome:
    """The link that lets somebody back into their own account.

    Sent to an address that may not belong to the person who asked — anyone can
    type an email into a reset form — so it says what to do if the request was
    not theirs, and names no detail about the account beyond the address it
    arrived at.

    ``app_url`` (patients, Phase 4) opens the MomCare app; the web link stays
    underneath because some mail clients will not open a custom-scheme link.
    """
    if app_url:
        links = (
            "Open this link on your phone to choose a new one in the MomCare app:\n\n"
            f"{app_url}\n\n"
            "If that link does not open the app, use this one instead:\n\n"
            f"{reset_url}\n\n"
        )
    else:
        links = f"Open the link below to choose a new one:\n\n{reset_url}\n\n"
    return _send(
        subject="Reset your MomCare password",
        body=(
            f"Hello {user.first_name or 'there'},\n\n"
            "Someone asked to reset the password for the MomCare account using "
            "this email address.\n\n"
            f"{links}"
            "The link works once and expires in one hour.\n\n"
            "If this was not you, no action is needed — your password has not "
            "changed and this link can be ignored. If you receive these "
            f"repeatedly, contact {SUPPORT_EMAIL}.\n\n"
            "— The MomCare team"
        ),
        to=user.email,
    )


def send_email_otp(user, code: str) -> EmailOutcome:
    """The six-digit code that proves a self-registered patient controls the
    address she signed up with. See ``core.users.models.EmailVerificationCode``
    for how the code itself is generated, hashed and expired.

    Phase 4: the message also carries an app link that opens the app with the
    code filled in. The code alone still works -- the link is a shortcut."""
    app_url = mobile_app_link("verify-email", email=user.email, code=code)
    shortcut = f"Or open this link on your phone to confirm in the MomCare app:\n\n{app_url}\n\n" if app_url else ""
    return _send(
        subject="Confirm your MomCare account",
        body=(
            f"Hello {user.first_name or 'there'},\n\n"
            "Use this code to confirm your email address and finish creating "
            "your MomCare account:\n\n"
            f"    {code}\n\n"
            f"{shortcut}"
            "It expires in 15 minutes. If you did not try to create an "
            f"account, no action is needed — contact {SUPPORT_EMAIL} if you "
            "receive these repeatedly.\n\n"
            "— The MomCare team"
        ),
        to=user.email,
    )
