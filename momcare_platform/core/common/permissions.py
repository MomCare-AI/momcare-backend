"""Role-based authorization via DRF permission classes.

Authorization is expressed as explicit, reusable permission classes — not Django
Groups or the model-permission system. This keeps the rules visible and aligned
with the API-first architecture.

A user's role comes from ``User.role`` (FK to ``users.Role``), matched by its
stable ``code``. Superusers bypass role checks.
"""

from __future__ import annotations

from django.conf import settings
from rest_framework.permissions import BasePermission


def user_role_code(user) -> str | None:
    """Return the user's role code, or None."""
    role = getattr(user, "role", None)
    return getattr(role, "code", None)


class HasRole(BasePermission):
    """Allow only authenticated users whose role code is in ``allowed_roles``.

    Superusers bypass the check. Subclass and set ``allowed_roles``.
    """

    allowed_roles: frozenset[str] = frozenset()

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.is_superuser:
            return True
        return user_role_code(user) in self.allowed_roles


class IsPlatformAdminAccount(HasRole):
    """The platform-admin role alone, with no two-factor condition. Only for
    the endpoints a platform admin needs in order to *set up* two-factor sign-in
    (``/api/auth/mfa/...``); everything else uses ``IsPlatformAdmin``."""

    allowed_roles = frozenset({settings.ROLE_PLATFORM_ADMIN})


class CanEnrolMfa(HasRole):
    """Phase 23 (design A6): the accounts that may turn on two-factor sign-in
    for themselves -- platform admins, and (opt-in) hospital and NGO
    administrators (``core/users/mfa.py::ENROLMENT_ROLES``)."""

    allowed_roles = frozenset({settings.ROLE_PLATFORM_ADMIN, settings.ROLE_HOSPITAL_ADMIN, settings.ROLE_NGO_ADMIN})

    def has_permission(self, request, view) -> bool:
        if not super().has_permission(request, view):
            return False
        # A platform account's second factor is managed only from the allowed
        # networks: a platform-admin token taken elsewhere could otherwise enrol
        # its own authenticator here and sign every other session out.
        from momcare_platform.core.platform_admin import ip_rules  # noqa: PLC0415

        if ip_rules.is_platform_account(request.user) and not ip_rules.allows(request):
            ip_rules.defer_refusal(request, request.user, where="mfa")
            self.message = ip_rules.IP_NOT_ALLOWED
            return False
        return True


def session_passed_mfa(request) -> bool:
    """Did this request's sign-in session pass a second factor? Read from the
    session named by the token's ``sid`` claim (Phase 4/9); a request with no
    session (Django session auth, a pre-sessions token) has not."""
    from django.apps import apps  # noqa: PLC0415

    from momcare_platform.core.common.jwt_auth import SESSION_CLAIM  # noqa: PLC0415

    token = getattr(request, "auth", None)
    try:
        session_id = token.get(SESSION_CLAIM) if token is not None else None
    except AttributeError:
        return False
    if not session_id:
        return False
    auth_session = apps.get_model("users", "AuthSession")
    try:
        return auth_session.objects.filter(pk=session_id, user=request.user, mfa_verified=True).exists()
    except ValueError, TypeError:
        return False


class IsPlatformAdmin(IsPlatformAdminAccount):
    """Momcare's own staff — sees across every hospital.

    Phase 9: with ``MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED`` on, the role is not
    enough -- the session must also have passed two-factor sign-in, so an
    account that never enrolled is refused (with ``code: mfa_required``) until
    it enrols (confirming marks the current session) or signs in with a code. Off, a password session works as
    before; an *enrolled* account still cannot get a session without a code
    (the login step-up), so enforcement is per account either way.
    """

    def has_permission(self, request, view) -> bool:
        if not super().has_permission(request, view):
            return False
        # Phase 23 (design A6): the admin IP allow-list, while any rule is
        # active. Checked on every console request, so a token taken
        # elsewhere is no use outside the allowed networks.
        from momcare_platform.core.platform_admin import ip_rules  # noqa: PLC0415

        if not ip_rules.allows(request):
            ip_rules.defer_refusal(request, request.user, where="console")
            self.message = ip_rules.IP_NOT_ALLOWED
            return False
        if not getattr(settings, "MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED", False):
            return True
        if session_passed_mfa(request):
            return True
        self.message = {
            "detail": (
                "Two-factor sign-in is required for the platform console. Set it up "
                "(/api/auth/mfa/setup/ then /api/auth/mfa/confirm/), or sign in again with your code."
            ),
            "code": "mfa_required",
        }
        return False


class IsHospitalAdmin(HasRole):
    allowed_roles = frozenset({settings.ROLE_HOSPITAL_ADMIN})


class IsProvider(HasRole):
    allowed_roles = frozenset({settings.ROLE_PROVIDER})


class IsCareManager(HasRole):
    allowed_roles = frozenset({settings.ROLE_CARE_MANAGER})


class IsNurse(HasRole):
    allowed_roles = frozenset({settings.ROLE_NURSE})


class IsPatient(HasRole):
    allowed_roles = frozenset({settings.ROLE_PATIENT})


class IsClinician(HasRole):
    """The roles that may make a clinical judgement about a patient.

    Deliberately excludes ``hospital_admin``. A hospital administrator runs the
    hospital's presence on the platform — staff, licence, oversight — and is not
    required to have any clinical training.

    This matters most for alerts. Acknowledging one stops the escalation ladder,
    and the ladder exists precisely so that an unanswered alert climbs *towards*
    the administrator. If the administrator can acknowledge, the ladder can be
    stopped by the person it was climbing to, with nobody having looked at the
    patient — and the record would say it was answered.

    Resolving is the same argument one step later: "recovered" and "handled" are
    clinical outcomes, and an alert nobody answered is evidence worth keeping
    visible rather than something to tidy away.
    """

    allowed_roles = frozenset(
        {
            settings.ROLE_PROVIDER,
            settings.ROLE_CARE_MANAGER,
            settings.ROLE_NURSE,
        },
    )


class IsFamilyMember(HasRole):
    """Phase 19 (design X4): a family member's app account -- no tenant; what it
    may read is decided by the woman's family grants, never by this role."""

    allowed_roles = frozenset({settings.ROLE_FAMILY_MEMBER})


class IsFamilyViewer(BasePermission):
    """The family views (Phase 19): a family member, or a patient account
    following a relative (design X4: grants are checked by grant, not by role).
    No superuser bypass, like ``IsNgoMember``: without a grant there is nothing
    to see, and the grant lookup is what scopes every read."""

    roles = frozenset({settings.ROLE_FAMILY_MEMBER, settings.ROLE_PATIENT})

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return user_role_code(user) in self.roles


class IsHospitalStaff(HasRole):
    """Any hospital-side staff role (admin/provider/care_manager/nurse) — excludes patients."""

    allowed_roles = frozenset(
        {
            settings.ROLE_HOSPITAL_ADMIN,
            settings.ROLE_PROVIDER,
            settings.ROLE_CARE_MANAGER,
            settings.ROLE_NURSE,
        },
    )


# ── NGO tenant (Phase 10A, decision D14) ─────────────────────────────────────

NGO_ROLE_CODES = frozenset({settings.ROLE_NGO_ADMIN, settings.ROLE_NGO_COORDINATOR})


class IsNgoMember(BasePermission):
    """An NGO admin or coordinator who belongs to an NGO.

    No superuser bypass, unlike ``HasRole``: a superuser has no NGO, and the
    NGO portal is one NGO's own data -- there is nothing for a cross-tenant
    account to see here (the platform console has its own NGO screens)."""

    roles: frozenset[str] = NGO_ROLE_CODES

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return user_role_code(user) in self.roles and getattr(user, "ngo_id", None) is not None


class IsNgoAdmin(IsNgoMember):
    """The NGO's administrator: members and service areas."""

    roles = frozenset({settings.ROLE_NGO_ADMIN})


# Phase 16 (design X4): everyone who belongs to an NGO -- the portal's two
# roles plus the field worker, who uses only the field app. Where "is one of
# this NGO's people" is meant (not "may use the NGO portal").
NGO_TENANT_ROLE_CODES = NGO_ROLE_CODES | frozenset({settings.ROLE_NGO_FIELD_WORKER})


class IsNgoFieldStaff(IsNgoMember):
    """The field app's endpoints (Phase 21): a field worker, coordinator or
    admin of an NGO. ``IsNgoMember`` deliberately stays the portal's two roles,
    so no existing NGO portal endpoint opens to a field worker."""

    roles = NGO_TENANT_ROLE_CODES
