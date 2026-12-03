"""Which client an account belongs in (``portal`` on the login ``user`` and
``/api/auth/me/``), Phase 16 design X4.

Every role is listed explicitly. An account whose role is not in the map --
a role added to the database without a decision about where it belongs, or an
account with no role at all -- **fails closed**: ``portal_for`` raises, and
login and ``/auth/me`` refuse it (403 ``role_not_supported``). Before Phase 16
anything unrecognised fell through to the hospital portal, so the two new
roles would have silently opened the clinical portal.
"""

from __future__ import annotations

from django.conf import settings

PORTAL_PLATFORM = "platform"
PORTAL_HOSPITAL = "hospital"
PORTAL_NGO = "ngo"
PORTAL_PATIENT_APP = "patient_app"
# Phase 16: the two app-only roles (no features use them yet).
PORTAL_NGO_FIELD_APP = "ngo_field_app"
PORTAL_FAMILY_APP = "family_app"

PORTAL_BY_ROLE: dict[str, str] = {
    settings.ROLE_PLATFORM_ADMIN: PORTAL_PLATFORM,
    settings.ROLE_HOSPITAL_ADMIN: PORTAL_HOSPITAL,
    settings.ROLE_PROVIDER: PORTAL_HOSPITAL,
    settings.ROLE_NURSE: PORTAL_HOSPITAL,
    settings.ROLE_CARE_MANAGER: PORTAL_HOSPITAL,
    settings.ROLE_PATIENT: PORTAL_PATIENT_APP,
    settings.ROLE_NGO_ADMIN: PORTAL_NGO,
    settings.ROLE_NGO_COORDINATOR: PORTAL_NGO,
    settings.ROLE_NGO_FIELD_WORKER: PORTAL_NGO_FIELD_APP,
    settings.ROLE_FAMILY_MEMBER: PORTAL_FAMILY_APP,
}

# Accounts whose emails (reset, verification, invitation) open the app rather
# than a web page: they have no web portal (design X4, "app-only accounts").
APP_ONLY_ROLES = frozenset(
    {settings.ROLE_PATIENT, settings.ROLE_FAMILY_MEMBER, settings.ROLE_NGO_FIELD_WORKER},
)

ROLE_NOT_SUPPORTED = {
    "detail": "This account's role is not supported by any MomCare app. Contact support.",
    "code": "role_not_supported",
}


class UnknownRole(ValueError):
    """The account's role has no portal: refuse, never guess."""


def portal_for(user) -> str:
    code = getattr(getattr(user, "role", None), "code", None)
    # A superuser with no hospital is the platform operator whatever role row
    # is attached (unchanged from Phase 10A).
    if code == settings.ROLE_PLATFORM_ADMIN or (
        getattr(user, "is_superuser", False) and not getattr(user, "organization_id", None)
    ):
        return PORTAL_PLATFORM
    portal = PORTAL_BY_ROLE.get(code) if isinstance(code, str) else None
    if portal is None:
        raise UnknownRole(code)
    return portal


def portal_or_none(user) -> str | None:
    try:
        return portal_for(user)
    except UnknownRole:
        return None
