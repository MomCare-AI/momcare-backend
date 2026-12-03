"""Who hears about an alert, in the portal and by email (Phase 7, D12, P1, D21).

``announce()`` is called by ``services.notify()`` every time a rung of the
ladder is told: on raise, on worsening and on every escalation (the existing
ladder, 24/7 -- D21; there is no on-call rota). It writes one in-app
notification per recipient and, where P1 allows, one email per recipient:

- **critical** -- the alert is High (raised, worsened or escalated): emailed,
  and cannot be muted;
- **non-critical** -- a Medium alert that nobody answered climbed to the
  clinical team or the administrator: emailed unless the recipient muted
  non-critical email;
- a Medium alert at its first rung is in-app only.

``email_family()`` sends her emergency contacts one email per High alert,
only with her ``family_alerts`` consent (D22), and never for a mental-health
screening alert (Phase 18, design X2): who (her first name), which
reading in plain words (no values), "please contact her or her care team",
the doctor's phone and a one-time "I am with her" link.

Every email body is built here and nowhere else, so the "no PHI beyond the
agreed text" rule has one place to read and one set of tests
(``tests/test_phase7_alert_emails.py``).
"""

from __future__ import annotations

from django.conf import settings
from django.utils import timezone

from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.notifications import outbox
from momcare_platform.core.notifications.channels import EMAIL, IN_APP, EmailContent, notify
from momcare_platform.core.notifications.models import EmailOutbox, Notification
from momcare_platform.core.patients.consents import has_consent
from momcare_platform.core.patients.emergency_contacts import contacts_for
from momcare_platform.core.patients.models import CONSENT_FAMILY_ALERTS
from momcare_platform.modules.pregnancy.alerts import escalation

CAUSE_RAISED = "raised"
CAUSE_WORSENED = "worsened"
CAUSE_ESCALATED = "escalated"

NOTIFICATION_TYPE = {
    CAUSE_RAISED: Notification.TYPE_ALERT_RAISED,
    CAUSE_WORSENED: Notification.TYPE_ALERT_WORSENED,
    CAUSE_ESCALATED: Notification.TYPE_ALERT_ESCALATED,
}

TARGET_KIND = "alert"

# Phase 18 (design X2): the screening alert's source.
MENTAL_HEALTH = "mental_health"

_HIGHER = ("severe_high", "above_normal")
_LOWER = ("severe_low", "below_normal")

# What a source means, in words she and her family can read.
_SOURCE_TEXT = {
    "symptom": "a symptom she reported",
    "lab": "a lab result",
    "sos": "an SOS from her app",
}


# ── Plain words ───────────────────────────────────────────────────────────────


def plain_reasons(alert) -> list[str]:
    """The reason in plain words: which kind of reading, and which way it went.

    Never the value, the unit, the guideline rule or the model's internals --
    this is what she reads in her app and what her family reads in an email."""
    if alert.source == MENTAL_HEALTH:
        # Neutral on purpose (design X2): no word of what she answered.
        return ["Her care team will contact her."]
    if alert.source != "vitals":
        return [f"Her care team was alerted about {_SOURCE_TEXT.get(alert.source, 'a health concern')}."]
    assessment = alert.assessment
    reasons = (getattr(assessment, "safety_net_reasons", None) or []) if assessment is not None else []
    lines: list[str] = []
    for reason in reasons:
        if reason.get("level") not in ("medium", "high"):
            continue
        label = reason.get("plain_label") or str(reason.get("label") or "a reading").lower()
        band = reason.get("band")
        if band in _HIGHER:
            line = f"Her {label} was higher than the safe range."
        elif band in _LOWER:
            line = f"Her {label} was lower than the safe range."
        else:
            line = f"Her {label} was outside the safe range."
        if line not in lines:
            lines.append(line)
    if not lines:
        lines.append("Her latest readings, taken together, need a check by her care team.")
    return lines


def _second_person(line: str) -> str:
    return line.replace("Her care team", "Your care team").replace("Her ", "Your ").replace(" her ", " your ")


def plain_reasons_for_her(alert) -> list[str]:
    if alert.source == MENTAL_HEALTH:
        return ["Your care team will contact you."]
    return [_second_person(line) for line in plain_reasons(alert)]


def _patient(alert):
    return alert.pregnancy.patient


def _hospital(alert):
    return _patient(alert).organization


def _local_time(alert, moment) -> str:
    tz = resolve_location_tz(_patient(alert).location)
    return timezone.localtime(moment, tz).strftime("%d %b %Y, %H:%M") + f" ({tz.key})"


def _portal_link(alert) -> str:
    return f"{settings.FRONTEND_URL.rstrip('/')}/alerts/{alert.id}"


# ── Staff ─────────────────────────────────────────────────────────────────────


def _in_app_text(alert, cause: str, tier: int) -> str:
    patient = _patient(alert)
    reason = alert.reasons[0] if alert.reasons else ""
    prefix = {
        CAUSE_RAISED: f"{alert.level.title()} alert",
        CAUSE_WORSENED: f"Alert worsened to {alert.level.title()}",
        CAUSE_ESCALATED: f"Unanswered {alert.level.title()} alert escalated to {escalation.tier_label(tier).lower()}",
    }[cause]
    text = f"{prefix} for {patient.full_name}"
    return f"{text}: {reason}" if reason else f"{text}."


def emails_staff(alert, cause: str, tier: int) -> tuple[bool, bool]:
    """``(send_email, critical)`` for one rung being told (P1)."""
    if alert.level == "high":
        return True, True
    if cause == CAUSE_ESCALATED and tier >= escalation.TIER_WARD:
        return True, False
    return False, False


def staff_subject(alert, cause: str, tier: int) -> str:
    if cause == CAUSE_ESCALATED:
        return f"MomCare: unanswered {alert.level.title()} alert escalated to you"
    return f"MomCare: {alert.level.title()} alert needs attention"


def staff_body(alert, cause: str, tier: int, recipient) -> str:
    """No patient name, no values, no clinical notes: the portal link is where
    the clinician sees who and what, after signing in."""
    hospital = _hospital(alert)
    happened = {
        CAUSE_RAISED: "has a new alert",
        CAUSE_WORSENED: "has an alert that has become more serious",
        CAUSE_ESCALATED: (
            f"has an alert nobody has acknowledged yet; it has now been escalated to "
            f"the {escalation.tier_label(tier).lower()}"
        ),
    }[cause]
    lines = [
        f"Hello {recipient.first_name or 'there'},",
        "",
        f"A patient at {hospital.name} {happened}.",
        "",
        f"Alert level: {alert.level.title()}",
        f"Raised: {_local_time(alert, alert.raised_at)}",
        "What it is about:",
        *(
            ["- A mental-health screening answer needs a clinician's call today."]
            if alert.source == MENTAL_HEALTH
            else [f"- {line}" for line in plain_reasons(alert)]
        ),
        "",
        "Please sign in to MomCare to see the patient and acknowledge the alert:",
        _portal_link(alert),
        "",
        "For her privacy this email does not name the patient or show her readings.",
        "",
        "— MomCare",
    ]
    return "\n".join(lines)


def announce(alert, tier: int, recipients: list, *, cause: str) -> None:
    """In-app for every recipient at this rung; email where P1 says so."""
    if not recipients:
        return
    send_email, critical = emails_staff(alert, cause, tier)
    notify(
        recipients,
        notification_type=NOTIFICATION_TYPE[cause],
        text=_in_app_text(alert, cause, tier),
        target_kind=Notification.TARGET_ALERT,
        target_id=alert.id,
        channels=(IN_APP, EMAIL) if send_email else (IN_APP,),
        email=EmailContent(
            subject=lambda user: staff_subject(alert, cause, tier),
            body=lambda user: staff_body(alert, cause, tier, user),
            target_kind=TARGET_KIND,
            target_id=alert.id,
            organization_id=_hospital(alert).id,
            reason=cause,
            critical=critical,
        )
        if send_email
        else None,
    )


# ── Family ────────────────────────────────────────────────────────────────────


def _doctor_contact(alert) -> tuple[str, str]:
    """(name, phone) of the assigned doctor; the hospital's phone when the
    doctor has none on file or nobody is assigned."""
    hospital = _hospital(alert)
    staff = alert.pregnancy.provider
    if staff is not None and staff.is_active and staff.user_id and staff.user.is_active:
        name = staff.user.get_full_name()
        phone = staff.user.phone or hospital.phone or ""
        return (f"Dr {name}" if name else "Her doctor"), phone
    return f"{hospital.name}", hospital.phone or ""


def family_subject(alert) -> str:
    return f"MomCare: {_patient(alert).first_name} may need you"


def family_body(alert, contact, presence_link: str) -> str:
    """Agreed text only (roadmap Phase 7, P1): her first name, which reading in
    plain words, "please contact her or her care team", the doctor's phone, the
    one-time link. No surname, no values, no diagnosis, no record numbers."""
    patient = _patient(alert)
    hospital = _hospital(alert)
    doctor, phone = _doctor_contact(alert)
    phone_line = f"{doctor}: {phone}" if phone else f"{doctor} (contact {hospital.name})"
    hours = settings.MOMCARE_PRESENCE_LINK_HOURS
    lines = [
        f"Hello {contact.name},",
        "",
        f"{patient.first_name}'s care team at {hospital.name} received an urgent alert from her "
        f"pregnancy monitoring at {_local_time(alert, alert.raised_at)}.",
        "",
        *plain_reasons(alert),
        "",
        "Please contact her, or her care team, as soon as you can.",
        phone_line,
        "",
        "If you are with her now, please tell her care team by opening this link "
        f"(it works once and expires after {hours} hours; no sign-in needed):",
        presence_link,
        "",
        f"You are receiving this because {patient.first_name} named you as an emergency contact "
        "and agreed to family alert emails. If this reached the wrong person, please ignore it.",
        "",
        "— MomCare",
    ]
    return "\n".join(lines)


def email_family(alert, *, reason: str) -> list[EmailOutbox]:
    """One email per High alert per emergency contact (P1), only with her
    ``family_alerts`` consent (D22). Without consent each contact still gets an
    outbox row (``skipped_no_consent``) so the alert shows why nobody was told."""
    if alert.level != "high":
        return []
    if alert.source == MENTAL_HEALTH:
        # Phase 18 (design X2): an email to her family would disclose a
        # mental-health concern. Never sent, whatever her consent says.
        return []
    patient = _patient(alert)
    contacts = contacts_for(patient)
    if not contacts:
        return []
    consented = has_consent(patient, CONSENT_FAMILY_ALERTS)
    return [
        outbox.send_family_email(
            contact,
            organization_id=patient.organization_id,
            target_kind=TARGET_KIND,
            target_id=alert.id,
            consented=consented,
            reason=reason,
            render=lambda link, contact=contact: (family_subject(alert), family_body(alert, contact, link)),
        )
        for contact in contacts
    ]
