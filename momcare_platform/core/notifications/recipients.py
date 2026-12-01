"""Who hears about what -- shared by the producers (Phase 7).

Per person, never "the hospital": a notice everyone shares is one that nobody
owns. Where a pregnancy has a care team, the team hears; where it has none, the
hospital's administrators do, so a notice is never addressed to nobody.

Reads run under ``bypass_rls()``: producers run in a hospital's request, in the
escalation sweep (no tenant) or on a worker, and the filters below name the one
hospital (or the one pregnancy) explicitly.
"""

from __future__ import annotations

from django.conf import settings

from momcare_platform.core.common.rls import bypass_rls

STAFF_ROLES = (
    settings.ROLE_HOSPITAL_ADMIN,
    settings.ROLE_PROVIDER,
    settings.ROLE_NURSE,
    settings.ROLE_CARE_MANAGER,
)


def _users():
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    return User.objects.filter(is_active=True).select_related("role")


def hospital_staff(organization_id) -> list:
    """Everyone hospital-side: who could already see a join request."""
    with bypass_rls():
        return list(_users().filter(organization_id=organization_id, role__code__in=STAFF_ROLES))


def hospital_admins(organization_id) -> list:
    with bypass_rls():
        return list(_users().filter(organization_id=organization_id, role__code=settings.ROLE_HOSPITAL_ADMIN))


def care_team(pregnancy) -> list:
    """The pregnancy's doctor, nurse and care manager (active ones only: a
    departed clinician is soft-deleted and still looks assigned), else the
    hospital's administrators."""
    if pregnancy is None:
        return []
    with bypass_rls():
        users = []
        for role in ("provider", "nurse", "care_manager"):
            staff = getattr(pregnancy, role, None)
            if staff is not None and staff.is_active and staff.user_id:
                user = staff.user
                if user.is_active:
                    users.append(user)
        if users:
            return users
        organization_id = pregnancy.patient.organization_id
    return hospital_admins(organization_id)


def patient_user(patient) -> list:
    """Her app account, if she has one (a walk-in patient may not)."""
    if patient is None or not patient.user_id:
        return []
    with bypass_rls():
        user = type(patient).objects.filter(pk=patient.pk).values_list("user", flat=True).first()
        if user is None:
            return []
        return list(_users().filter(pk=user))
