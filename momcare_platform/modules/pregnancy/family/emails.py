"""The family invitation email (Phase 19, design P4).

Agreed text only, like the family alert email (P1): her first name, the
relation she gave, what they will be able to see (the scope names in words),
the link that opens the app (``opens_app``: a family account is app-only), its
lifetime, and that it can be ignored. Never her surname, her hospital record,
a reading or a diagnosis. Sent through the shared best-effort sender
(``common/mail.py``: queued with a broker, inline otherwise, never raises).
"""

from __future__ import annotations

from django.conf import settings

from momcare_platform.core.common.links import mobile_app_link
from momcare_platform.core.common.mail import SUPPORT_EMAIL, EmailOutcome, _send
from momcare_platform.modules.pregnancy.family.models import SCOPE_CHOICES, FamilyAccessGrant
from momcare_platform.modules.pregnancy.family.tokens import make_token

SCOPE_WORDS = {
    "pregnancy_progress": "how far along her pregnancy is",
    "appointments": "her upcoming appointments",
    "birth_plan": "her birth plan",
    "alerts": "her alert history, in plain words",
    "emergency": "an open emergency request and her hospital's phone",
}
assert set(SCOPE_WORDS) == {code for code, _ in SCOPE_CHOICES}  # noqa: S101 - one entry per scope


def invite_token(grant: FamilyAccessGrant) -> str:
    return make_token(grant)


def invite_link(grant: FamilyAccessGrant) -> str | None:
    """``momcare://family-invite?invitation=<id>&token=<token>`` (or the
    universal-link form); None when app links are switched off."""
    return mobile_app_link("family-invite", invitation=str(grant.pk), token=invite_token(grant))


def subject(grant: FamilyAccessGrant) -> str:
    return f"MomCare: {grant.patient_user.first_name or 'A family member'} invited you to follow her pregnancy"


def body(grant: FamilyAccessGrant) -> str:
    her = grant.patient_user.first_name or "A family member"
    hours = settings.MOMCARE_FAMILY_INVITE_HOURS
    link = invite_link(grant)
    seen = [SCOPE_WORDS[s] for s in grant.scopes if s in SCOPE_WORDS]
    how = (
        f"Open this link on your phone to accept (it works once and expires after {hours} hours):\n\n{link}"
        if link
        else (
            "Open the MomCare app, choose 'I was invited by family' and enter this invitation:\n\n"
            f"Invitation: {grant.pk}\nCode: {invite_token(grant)}\n\n"
            f"(It works once and expires after {hours} hours.)"
        )
    )
    lines = [
        f"Hello {grant.name},",
        "",
        f"{her} has invited you, as her {grant.relation.lower()}, to follow her pregnancy in the MomCare app.",
        "",
        "You will be able to see " + ", ".join(seen) + ". Nothing else: never her readings, test results or notes.",
        "",
        how,
        "",
        "If you are new to MomCare you will choose your own password when you accept. "
        f"{her} can stop sharing at any time.",
        "",
        f"If this reached the wrong person, please ignore it, or tell {SUPPORT_EMAIL}.",
        "",
        "— MomCare",
    ]
    return "\n".join(lines)


def send_invitation(grant: FamilyAccessGrant) -> EmailOutcome:
    return _send(subject=subject(grant), body=body(grant), to=grant.invite_email)
