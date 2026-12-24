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
        # Neither the address nor the subject: both can be personal data (a
        # family email's subject holds her first name) and logs are not the
        # place for it.
        logger.exception("Failed to send an email")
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


def _first(user, fallback: str = "there") -> str:
    return getattr(user, "first_name", "") or fallback


def send_template(key: str, context: dict, to: str) -> EmailOutcome:
    """Render email ``key`` (the published wording, or the code default:
    ``email_templates.render``) and send it best-effort. Phase 20: every
    overridable email goes through here; the alert, family and ops emails do
    not (their wording is locked)."""
    from momcare_platform.core.common import email_templates  # noqa: PLC0415

    subject, body = email_templates.render(key, context)
    return _send(subject=subject, body=body, to=to)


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
    return send_template(
        "hospital_application_received",
        {
            "first_name": _first(user),
            "hospital_name": organization.name,
            "address": address,
            "hospital_phone": organization.phone,
            "hospital_email": organization.email,
            "sign_in_email": user.email,
            "support_email": SUPPORT_EMAIL,
        },
        user.email,
    )


def send_application_approved(user, organization) -> EmailOutcome:
    return send_template(
        "hospital_approved",
        {"first_name": _first(user), "hospital_name": organization.name, "sign_in_email": user.email},
        user.email,
    )


def send_application_rejected(user, organization, note: str = "") -> EmailOutcome:
    return send_template(
        "hospital_rejected",
        {
            "first_name": _first(user),
            "hospital_name": organization.name,
            "note_block": f"\nReviewer's note:\n{note}\n" if note else "",
            "note": note or "",
            "support_email": SUPPORT_EMAIL,
        },
        user.email,
    )


def send_hospital_suspended(user, organization, note: str = "") -> EmailOutcome:
    """Phase 9: a suspension used to send nothing, so a hospital found out at
    the sign-in screen, mid-shift, with no reason given. The reason is
    required for a suspension (``organization/review.py``) and is quoted."""
    return send_template(
        "hospital_suspended",
        {
            "first_name": _first(user),
            "hospital_name": organization.name,
            "reason_block": f"\nReason given:\n{note}\n" if note else "",
            "reason": note or "",
            "support_email": SUPPORT_EMAIL,
        },
        user.email,
    )


def send_hospital_reactivated(user, organization, note: str = "") -> EmailOutcome:
    """The suspension was lifted. Not the approval email: that one tells a new
    hospital to start onboarding staff, which this hospital already did."""
    return send_template(
        "hospital_reactivated",
        {
            "first_name": _first(user),
            "hospital_name": organization.name,
            "note_block": f"\nNote from the platform team:\n{note}\n" if note else "",
            "note": note or "",
            "support_email": SUPPORT_EMAIL,
        },
        user.email,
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
    return send_template(
        "staff_invitation",
        {
            "first_name": _first(user),
            "hospital_name": organization.name,
            "role_name": user.role.name,
            "link": invite_url,
            "link_hours": _invite_hours(),
            "email": user.email,
            "support_email": SUPPORT_EMAIL,
        },
        user.email,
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
    return send_template(
        "password_reset",
        {"first_name": _first(user), "links": links, "support_email": SUPPORT_EMAIL},
        user.email,
    )


def send_email_otp(user, code: str) -> EmailOutcome:
    """The six-digit code that proves a self-registered patient controls the
    address she signed up with. See ``core.users.models.EmailVerificationCode``
    for how the code itself is generated, hashed and expired.

    Phase 4: the message also carries an app link that opens the app with the
    code filled in. The code alone still works -- the link is a shortcut."""
    app_url = mobile_app_link("verify-email", email=user.email, code=code)
    shortcut = f"Or open this link on your phone to confirm in the MomCare app:\n\n{app_url}\n\n" if app_url else ""
    return send_template(
        "email_verification",
        {"first_name": _first(user), "code": code, "app_link_block": shortcut, "support_email": SUPPORT_EMAIL},
        user.email,
    )
