"""The wording of the overridable transactional emails (Phase 20, design A4/X10).

Every email listed here is written as a **template**: a subject and a plain-text
body with ``{placeholder}`` slots, filled from a context the sending code
builds. The text below is the **code default**, and it always stays: a platform
admin may publish a reworded version through the content console
(``core/content``), and :func:`render` uses it only while it is published *and*
still passes the checks. Anything wrong with an override at send time -- a
placeholder the code no longer supplies, a version edited in the database by
hand, the content table unreachable -- falls back to the default below and logs
the version id (never the text or the recipient). A bad edit can change the
wording of an email; it can never stop one being sent.

**Template syntax** is deliberately tiny and safe: ``{name}`` where ``name`` is
one of the email's whitelisted placeholders, nothing else. No attribute access,
no format specs, no conditionals, no literal braces (``str.format`` would let an
edited template read ``{user.password}``; this renderer cannot). A placeholder
the email *needs* -- the invitation's link, the verification code, the reason
a decision was taken -- is ``required``: a version without it is refused at
save, at approval and at publication.

**Locked** (never in this catalogue, so never overridable): the alert emails to
staff, the family alert email and the family invitation (their wording is the
P1/Phase 7 agreement and is tested for PHI), and the ops heartbeat email.
``LOCKED_EMAIL_KEYS`` names them so the console can say why.

The defaults render byte-for-byte what the senders wrote before Phase 20; the
conditional parts (a reviewer's note, the app link) are built by the sender and
passed in as ``*_block`` placeholders, so their wording stays in code.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

SIGN_OFF = "— The MomCare team"
SUBJECT_MAX = 200
BODY_MAX = 10_000

_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]*)\}")


class TemplateError(ValueError):
    """A template that cannot be used. ``errors`` maps a field to messages."""

    def __init__(self, errors: dict[str, list[str]]):
        super().__init__("; ".join(f"{k}: {' '.join(v)}" for k, v in errors.items()))
        self.errors = errors


@dataclass(frozen=True)
class EmailTemplate:
    key: str
    label: str
    subject: str
    body: str
    # name -> what it holds (shown in the console).
    placeholders: Mapping[str, str]
    required: tuple[str, ...] = ()
    # A context the render test and the console preview fill the template with.
    sample: Mapping[str, str] = field(default_factory=dict)


def placeholders_in(text: str) -> list[str]:
    """The placeholder names used in ``text``. Raises ``TemplateError`` on a
    brace that is not part of a ``{name}`` placeholder."""
    leftover = _PLACEHOLDER.sub("", text)
    if "{" in leftover or "}" in leftover:
        raise TemplateError(
            {"template": ["Curly braces may only enclose a placeholder name, for example {first_name}."]}
        )
    return [match.group(1) for match in _PLACEHOLDER.finditer(text)]


# Never in a subject (review batch 50): secrets (link, code) and values that
# may span lines (address, reason, message).
# Review batch 61: also every name whose value may hold a line break -- a
# subject passed its one-line sample at approval and then fell back on every
# real send with a multi-line note.
SUBJECT_BARRED = frozenset(
    {"link", "links", "code", "address", "reason", "message", "note", "note_block", "reason_block", "app_link_block"}
)


def check(template: EmailTemplate, subject, body) -> dict[str, list[str]]:
    """Every reason ``subject``/``body`` cannot replace ``template``'s
    wording, by field. Empty when it can."""
    errors: dict[str, list[str]] = {}
    used: set[str] = set()
    for name, text, limit in (("subject", subject, SUBJECT_MAX), ("body", body, BODY_MAX)):
        if not isinstance(text, str) or not text.strip():
            errors.setdefault(name, []).append("This field is required.")
            continue
        if len(text) > limit:
            errors.setdefault(name, []).append(f"At most {limit} characters.")
        if name == "subject" and ("\n" in text or "\r" in text):
            errors.setdefault(name, []).append("A subject is a single line.")
        try:
            names = placeholders_in(text)
        except TemplateError as exc:
            errors.setdefault(name, []).extend(exc.errors["template"])
            continue
        if name == "subject":
            # Review batch 50: a subject is a single header line, shown before
            # the email is opened (and, until 24 Dec 2026, logged when a send
            # failed). A one-time link or code does not belong there, and an
            # address or a free-text value can hold line breaks that make
            # every send fail.
            barred = sorted(set(names) & SUBJECT_BARRED)
            if barred:
                errors.setdefault(name, []).append(
                    f"Not allowed in a subject: {', '.join('{' + n + '}' for n in barred)}. Use them in the body."
                )
        unknown = sorted(set(names) - set(template.placeholders))
        if unknown:
            errors.setdefault(name, []).append(
                f"Unknown placeholder(s): {', '.join('{' + n + '}' for n in unknown)}. "
                f"Allowed: {', '.join('{' + n + '}' for n in template.placeholders)}."
            )
        used.update(names)
    missing = [name for name in template.required if name not in used]
    if missing and "subject" not in errors and "body" not in errors:
        errors.setdefault("body", []).append(
            f"Required placeholder(s) missing: {', '.join('{' + n + '}' for n in missing)}."
        )
    return errors


def fill(text: str, context: Mapping[str, object]) -> str:
    """Substitute every ``{name}``. A name missing from ``context`` raises
    ``KeyError`` (the caller falls back to the default)."""
    return _PLACEHOLDER.sub(lambda match: str(context[match.group(1)]), text)


def render_text(template: EmailTemplate, subject, body, context: Mapping[str, object]) -> tuple[str, str]:
    """Check, then fill. Raises ``TemplateError`` / ``KeyError``."""
    errors = check(template, subject, body)
    if errors:
        raise TemplateError(errors)
    filled = fill(subject, context)
    if "\n" in filled or "\r" in filled:
        # Backstop: a value with a line break would make every send fail.
        raise TemplateError({"subject": ["The filled subject is not a single line."]})
    return filled, fill(body, context)


def _published_override(key: str):
    """``(version_id, payload)`` of the published override, or None. Never
    raises: a missing table or any database error reads as "no override", and
    the lookup runs in a savepoint so a failure cannot poison the caller's
    transaction."""
    try:
        from django.db import transaction  # noqa: PLC0415

        from momcare_platform.core.content import services  # noqa: PLC0415

        with transaction.atomic():
            return services.published_payload("email_template", key)
    except Exception:  # noqa: BLE001 - an override must never stop an email
        logger.warning("Could not read the published wording of email_template/%s; using the default", key)
        return None


def render(key: str, context: Mapping[str, object]) -> tuple[str, str]:
    """``(subject, body)`` of email ``key``: the published override when there
    is one that works, else the code default."""
    template = TEMPLATES[key]
    override = _published_override(key)
    if override is not None:
        version_id, payload = override
        try:
            return render_text(template, payload.get("subject"), payload.get("body"), context)
        except Exception:  # noqa: BLE001 - fall back, never fail the email
            # The version id and key only: the text and the context hold
            # names, links and addresses, which logs never carry.
            logger.warning(
                "Published content version %s (email_template/%s) failed at send time; the code default was used",
                version_id,
                key,
            )
    return fill(template.subject, context), fill(template.body, context)


# ── Shared placeholder descriptions ──────────────────────────────────────────

_FIRST = {"first_name": "The recipient's first name ('there' when unknown)."}
_SUPPORT = {"support_email": "The MomCare support address (settings.SUPPORT_EMAIL)."}
_HOSPITAL = {"hospital_name": "The hospital's name."}
_NGO = {"ngo_name": "The NGO's name."}
_SAMPLE_COMMON = {
    "first_name": "Amina",
    "support_email": "support@momcare.example",
    "hospital_name": "City Maternity Hospital",
    "ngo_name": "Hope Foundation",
}


def _t(key, label, subject, body, placeholders, required=(), sample=None) -> EmailTemplate:
    merged = {**_SAMPLE_COMMON, **(sample or {})}
    return EmailTemplate(
        key=key,
        label=label,
        subject=subject,
        body=body,
        placeholders=placeholders,
        required=tuple(required),
        sample={name: merged.get(name, f"<{name}>") for name in placeholders},
    )


_TEMPLATE_LIST: tuple[EmailTemplate, ...] = (
    # ── Hospital applications and decisions (Phase 1 / Phase 9) ──────────────
    _t(
        "hospital_application_received",
        "Hospital application received",
        "MomCare: we received your application for {hospital_name}",
        "Hello {first_name},\n\n"
        "Thank you for registering {hospital_name} on MomCare.\n\n"
        "What you submitted\n"
        "-------------------\n"
        "Organization: {hospital_name}\n"
        "Address: {address}\n"
        "Organization phone: {hospital_phone}\n"
        "Organization email: {hospital_email}\n"
        "Sign-in email: {sign_in_email}\n\n"
        "What happens next\n"
        "-----------------\n"
        "A platform administrator will verify your hospital before granting access.\n\n"
        "You will not be able to sign in until that review is complete. We will "
        "email you as soon as a decision is made.\n\n"
        "If any of the details above are wrong, or if you did not register this "
        "hospital, please contact {support_email}.\n\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            **_HOSPITAL,
            "address": "The address as submitted (several lines).",
            "hospital_phone": "The hospital's phone as submitted.",
            "hospital_email": "The hospital's email as submitted.",
            "sign_in_email": "The applicant's sign-in address.",
            **_SUPPORT,
        },
        sample={
            "address": "12 Mall Road\nLahore, Punjab 54000\nPakistan",
            "hospital_phone": "0421234567",
            "hospital_email": "info@citymaternity.example",
            "sign_in_email": "amina@citymaternity.example",
        },
    ),
    _t(
        "hospital_approved",
        "Hospital approved",
        "MomCare: {hospital_name} has been approved",
        "Hello {first_name},\n\n"
        "{hospital_name} has been approved. You can now sign in with "
        "{sign_in_email} and begin onboarding your clinical team.\n\n"
        "Doctors, nurses and care managers do not register themselves — you onboard "
        "them from Doctors & Staff, and each new account's sign-in details are "
        "emailed to them directly.\n\n"
        f"{SIGN_OFF}",
        {**_FIRST, **_HOSPITAL, "sign_in_email": "The administrator's sign-in address."},
        sample={"sign_in_email": "amina@citymaternity.example"},
    ),
    _t(
        "hospital_rejected",
        "Hospital application not approved",
        "MomCare: application for {hospital_name} was not approved",
        "Hello {first_name},\n\n"
        "After review, the application for {hospital_name} has not been approved, "
        "so sign-in remains unavailable.\n"
        "{note_block}\n"
        "If you believe this is a mistake, reply to {support_email} with your licence "
        "details and we will look again.\n\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            **_HOSPITAL,
            "note_block": "\"Reviewer's note:\" and the reviewer's note on their own lines, or nothing.",
            "note": "The reviewer's note alone (may be empty).",
            **_SUPPORT,
        },
        sample={"note_block": "\nReviewer's note:\nThe licence scan is unreadable.\n", "note": "The licence scan..."},
    ),
    _t(
        "hospital_suspended",
        "Hospital suspended",
        "MomCare: access for {hospital_name} has been suspended",
        "Hello {first_name},\n\n"
        "Access to MomCare for {hospital_name} has been suspended by the platform "
        "team. Nobody at the hospital can sign in until it is restored.\n"
        "{reason_block}\n"
        "Patient records are kept unchanged while access is suspended.\n\n"
        "To resolve this, contact {support_email}.\n\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            **_HOSPITAL,
            "reason_block": '"Reason given:" and the reason on their own lines, or nothing.',
            "reason": "The reason alone (may be empty).",
            **_SUPPORT,
        },
        sample={"reason_block": "\nReason given:\nLicence expired.\n", "reason": "Licence expired."},
    ),
    _t(
        "hospital_reactivated",
        "Hospital reactivated",
        "MomCare: access for {hospital_name} has been restored",
        "Hello {first_name},\n\n"
        "The suspension of {hospital_name} has been lifted. You and your team can "
        "sign in to MomCare again.\n"
        "{note_block}\n"
        "If you have any questions, contact {support_email}.\n\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            **_HOSPITAL,
            "note_block": '"Note from the platform team:" and the note on their own lines, or nothing.',
            "note": "The note alone (may be empty).",
            **_SUPPORT,
        },
        sample={"note_block": "\nNote from the platform team:\nLicence renewed.\n", "note": "Licence renewed."},
    ),
    # ── Accounts ───────────────────────────────────────────────────────────────
    _t(
        "staff_invitation",
        "Hospital staff invitation",
        "Activate your MomCare account for {hospital_name}",
        "Hello {first_name},\n\n"
        "An account has been created for you on MomCare, for {hospital_name}, "
        "as {role_name}.\n\n"
        "To finish setting it up, choose your own password here:\n\n"
        "{link}\n\n"
        "The link can only be used once, and expires after {link_hours} hours. If it has "
        'expired by the time you get to it, use "Forgot password" on the sign-in '
        "screen with this address ({email}) and you will be sent a fresh one.\n\n"
        "Nobody at MomCare — including your hospital administrator — can see your "
        "password once you set it.\n\n"
        "If you were not expecting this account, contact {support_email}.\n\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            **_HOSPITAL,
            "role_name": "The account's role (Provider, Nurse ...).",
            "link": "The one-time link that sets the password (required).",
            "link_hours": "How many hours the link lasts.",
            "email": "The invited address.",
            **_SUPPORT,
        },
        required=("link",),
        sample={
            "role_name": "Nurse",
            "link": "https://momcare.example/set-password/abc/def",
            "link_hours": "72",
            "email": "nurse@citymaternity.example",
        },
    ),
    _t(
        "password_reset",
        "Password reset",
        "Reset your MomCare password",
        "Hello {first_name},\n\n"
        "Someone asked to reset the password for the MomCare account using "
        "this email address.\n\n"
        "{links}"
        "The link works once and expires in one hour.\n\n"
        "If this was not you, no action is needed — your password has not "
        "changed and this link can be ignored. If you receive these "
        "repeatedly, contact {support_email}.\n\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            "links": "The reset link(s) with their one-line instructions (the app link first for app accounts; "
            "required).",
            **_SUPPORT,
        },
        required=("links",),
        sample={"links": "Open the link below to choose a new one:\n\nhttps://momcare.example/reset-password/x/y\n\n"},
    ),
    _t(
        "email_verification",
        "Email verification code",
        "Confirm your MomCare account",
        "Hello {first_name},\n\n"
        "Use this code to confirm your email address and finish creating "
        "your MomCare account:\n\n"
        "    {code}\n\n"
        "{app_link_block}"
        "It expires in 15 minutes. If you did not try to create an "
        "account, no action is needed — contact {support_email} if you "
        "receive these repeatedly.\n\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            "code": "The six-digit code (required).",
            "app_link_block": "A line and the app link that fills the code in, or nothing.",
            **_SUPPORT,
        },
        required=("code",),
        sample={
            "code": "123456",
            "app_link_block": "Or open this link on your phone to confirm in the MomCare app:\n\n"
            "momcare://verify-email?code=123456\n\n",
        },
    ),
    # ── NGO applications and members (Phase 10A) ──────────────────────────────
    _t(
        "ngo_application_received",
        "NGO application received",
        "MomCare: we received the application for {ngo_name}",
        "Hello {first_name},\n\n"
        "Thank you for applying to join MomCare's band programme as {ngo_name}.\n\n"
        "What happens next: the MomCare team checks your registration certificate and "
        "authorisation letter against the issuing authority by hand. We will email this "
        "address when the review starts, if we need anything else, and when it is decided.\n\n"
        "Registration number on the application: {registration_number}\n\n"
        "If any detail is wrong, reply to {support_email}.\n\n"
        f"{SIGN_OFF}",
        {**_FIRST, **_NGO, "registration_number": "The registration number on the application.", **_SUPPORT},
        sample={"registration_number": "RS-0042"},
    ),
    _t(
        "ngo_review_started",
        "NGO review started",
        "MomCare: the review of {ngo_name} has started",
        "Hello {first_name},\n\n"
        "A member of the MomCare team has started reviewing the application for {ngo_name}. "
        "No action is needed from you unless we ask for more information.\n\n"
        f"{SIGN_OFF}",
        {**_FIRST, **_NGO},
    ),
    _t(
        "ngo_info_requested",
        "NGO: more information requested",
        "MomCare: more information needed for {ngo_name}",
        "Hello {first_name},\n\n"
        "To finish reviewing the application for {ngo_name}, the MomCare team needs the "
        "following:\n\n"
        "{message}\n\n"
        "Please reply to {support_email} with the information or documents, quoting "
        "registration number {registration_number}.\n\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            **_NGO,
            "message": "What the reviewer asked for (required).",
            "registration_number": "The registration number on the application.",
            **_SUPPORT,
        },
        required=("message",),
        sample={
            "message": "Please send the authorisation letter signed by your director.",
            "registration_number": "RS-0042",
        },
    ),
    _t(
        "ngo_verified",
        "NGO verified (with the admin's invitation)",
        "MomCare: {ngo_name} is now {badge}",
        "Hello {first_name},\n\n"
        "{ngo_name} has been verified and now shows the badge “{badge}”. "
        "(MomCare checked your documents by hand; this is not a government verification.)\n\n"
        "An NGO administrator account has been created for you ({admin_email}). "
        "Choose your own password here to sign in to the NGO portal:\n\n"
        "{link}\n\n"
        "The link works once and expires after {link_hours} hours. If it has "
        'expired, use "Forgot password" on the NGO sign-in page with this address.\n\n'
        f"{SIGN_OFF}",
        {
            **_FIRST,
            **_NGO,
            "badge": "The badge text (always 'Verified by MomCare').",
            "admin_email": "The NGO administrator's sign-in address.",
            "link": "The one-time link that sets the password (required).",
            "link_hours": "How many hours the link lasts.",
        },
        required=("link",),
        sample={
            "badge": "Verified by MomCare",
            "admin_email": "zara@hope.example",
            "link": "https://momcare.example/reset-password/ngo/abc/def",
            "link_hours": "72",
        },
    ),
    _t(
        "ngo_rejected",
        "NGO application not approved",
        "MomCare: the application for {ngo_name} was not approved",
        "Hello {first_name},\n\n"
        "After review, the application for {ngo_name} was not approved.\n\n"
        "Reason given:\n{reason}\n\n"
        "You are welcome to apply again with updated details and documents. "
        "Questions: {support_email}.\n\n"
        f"{SIGN_OFF}",
        {**_FIRST, **_NGO, "reason": "The reason given (required).", **_SUPPORT},
        required=("reason",),
        sample={"reason": "The registration certificate could not be confirmed."},
    ),
    _t(
        "ngo_suspended",
        "NGO suspended",
        "MomCare: access for {ngo_name} has been suspended",
        "Hello {first_name},\n\n"
        "Access to the MomCare NGO portal for {ngo_name} has been suspended by the platform "
        "team. Nobody at the NGO can sign in until it is restored.\n\n"
        "Reason given:\n{reason}\n\n"
        "Band and loan records are kept unchanged while access is suspended.\n\n"
        "To resolve this, contact {support_email}.\n\n"
        f"{SIGN_OFF}",
        {**_FIRST, **_NGO, "reason": "The reason given (required).", **_SUPPORT},
        required=("reason",),
        sample={"reason": "A complaint is being investigated."},
    ),
    _t(
        "ngo_reactivated",
        "NGO reactivated",
        "MomCare: access for {ngo_name} has been restored",
        "Hello {first_name},\n\n"
        "The suspension of {ngo_name} has been lifted; your team can sign in again.\n"
        "{note_block}\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            **_NGO,
            "note_block": '"Note from the platform team:" and the note on their own lines, or nothing.',
            "note": "The note alone (may be empty).",
        },
        sample={"note_block": "\nNote from the platform team:\nResolved.\n", "note": "Resolved."},
    ),
    _t(
        "ngo_member_invitation",
        "NGO member invitation",
        "Activate your MomCare account for {ngo_name}",
        "Hello {first_name},\n\n"
        "An account has been created for you on the MomCare NGO portal, for {ngo_name}, as {role_name}.\n\n"
        "To finish setting it up, choose your own password here:\n\n"
        "{link}\n\n"
        "The link can only be used once, and expires after {link_hours} hours. If it has "
        'expired, use "Forgot password" on the NGO sign-in page with this address '
        "({email}).\n\n"
        "Nobody at MomCare or your NGO can see your password once you set it.\n\n"
        "If you were not expecting this account, contact {support_email}.\n\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            **_NGO,
            "role_name": "The member's role (NGO Coordinator ...).",
            "link": "The one-time link that sets the password (required).",
            "link_hours": "How many hours the link lasts.",
            "email": "The invited address.",
            **_SUPPORT,
        },
        required=("link",),
        sample={
            "role_name": "NGO Coordinator",
            "link": "https://momcare.example/reset-password/ngo/abc/def",
            "link_hours": "72",
            "email": "sana@hope.example",
        },
    ),
    # Phase 21 (design X4): a field worker's account is app-only, so the
    # invitation opens the field app (the NGO reset page underneath).
    _t(
        "ngo_field_worker_invitation",
        "NGO field worker invitation",
        "Activate your MomCare field app account for {ngo_name}",
        "Hello {first_name},\n\n"
        "{ngo_name} has created an account for you on the MomCare field app, as a field worker.\n\n"
        "To finish setting it up, choose your own password.\n\n"
        "{links}"
        "The link can only be used once, and expires after {link_hours} hours. If it has "
        'expired, use "Forgot password" in the app with this address ({email}).\n\n'
        "Nobody at MomCare or your NGO can see your password once you set it.\n\n"
        "If you were not expecting this account, contact {support_email}.\n\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            **_NGO,
            "links": "The one-time link(s) that set the password: the app link first, the web page under it "
            "(required).",
            "link_hours": "How many hours the link lasts.",
            "email": "The invited address.",
            **_SUPPORT,
        },
        required=("links",),
        sample={
            "links": "Open this link on your phone to choose it in the MomCare field app:\n\n"
            "momcare://reset-password?uid=abc&token=def\n\n",
            "link_hours": "72",
            "email": "rubina@hope.example",
        },
    ),
    # ── Her appointment reminder (Phase 8; never the video link, Phase 19) ────
    _t(
        "appointment_reminder",
        "Appointment reminder (to her)",
        "Reminder: your appointment tomorrow",
        "Dear {first_name},\n\n"
        "This is a reminder of your {appointment_type} appointment on {when} "
        "{where}.\n\n"
        "If you cannot come, please cancel or move it in the MomCare app so someone else can use the time.\n\n"
        "MomCare\n{frontend_url}",
        {
            "first_name": "Her first name ('patient' when unknown).",
            "appointment_type": "The kind of appointment, lower case (antenatal visit, review ...).",
            "when": "The date and time, in her location's time zone.",
            "where": "'at <place>', or for a video call the instruction to join in the app (never the link).",
            "frontend_url": "The MomCare web address.",
        },
        sample={
            "first_name": "Ayesha",
            "appointment_type": "antenatal visit",
            "when": "Wed 09 Dec 2026, 10:30",
            "where": "at Main Wing",
            "frontend_url": "https://momcare.example",
        },
    ),
    # ── Support desk (Phase 20, A5) ────────────────────────────────────────────
    _t(
        "support_ticket_reply",
        "Support desk: the MomCare team replied",
        "MomCare support: a reply on your request {ticket_reference}",
        "Hello {first_name},\n\n"
        "The MomCare team replied to your support request {ticket_reference} "
        '("{ticket_subject}").\n\n'
        "Sign in to MomCare to read the reply and answer it:\n\n"
        "{portal_url}\n\n"
        "Please never put patient details (names, ID numbers, MRNs, phone numbers) in a "
        "support request.\n\n"
        f"{SIGN_OFF}",
        {
            **_FIRST,
            "ticket_reference": "The request's reference, e.g. T-1A2B3C4D.",
            "ticket_subject": "The request's subject line.",
            "portal_url": "The address of the portal the requester signs in to.",
        },
        sample={
            "ticket_reference": "T-1A2B3C4D",
            "ticket_subject": "Cannot export the monthly report",
            "portal_url": "https://momcare.example",
        },
    ),
)

TEMPLATES: dict[str, EmailTemplate] = {template.key: template for template in _TEMPLATE_LIST}

# Emails whose wording is never overridable (design X10): their text is the
# P1 / Phase 7 PHI agreement (tested for PHI) or an operational alarm.
LOCKED_EMAIL_KEYS: dict[str, str] = {
    "alert_staff": "Alert emails to the care team (raised, worsened, escalated): agreed wording, tested for PHI.",
    "alert_family": "The family alert email: agreed wording (first name, plain reason, doctor's phone), tested for PHI.",
    "family_invitation": "The family access invitation (Phase 19): agreed wording, never her surname or record.",
    "ops_heartbeat": "The operations alarm when alert escalation stops running.",
}
