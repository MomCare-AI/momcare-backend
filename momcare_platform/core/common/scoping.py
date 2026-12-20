"""Tenant (Organization) row scoping — the enforcement half of the B2B
multi-tenant design (architecture blueprint §2/§8).

MomCare is shared-schema multi-tenant: every hospital is one ``Organization``
row, and every tenant-owned table carries (directly or via a FK chain)
an ``organization`` column. This module is the *application-level* half of
the two-layer defense — Postgres Row-Level Security (added per-app via a
migration once each app's schema is final) is the second, independent layer.
A missed ``.filter()`` here should never be the only thing standing between
one hospital's data and another's.

``platform_admin`` and superusers are not tenant-restricted — they operate
across every hospital. Every other role belongs to exactly one Organization
(``User.organization``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.apps import apps
from django.conf import settings
from django.db import transaction

from momcare_platform.core.common.permissions import user_role_code

if TYPE_CHECKING:
    from rest_framework.request import Request


def sees_all_organizations(user) -> bool:
    """Platform admins and superusers are not tenant-restricted."""
    if not (user and user.is_authenticated):
        return False
    return user.is_superuser or user_role_code(user) == settings.ROLE_PLATFORM_ADMIN


def user_organization_id(user):
    """The single Organization id a non-platform-admin user belongs to, or None."""
    if not (user and user.is_authenticated):
        return None
    return user.organization_id


class OrganizationScopedQuerysetMixin:
    """Filter a viewset queryset to the requesting user's hospital.

    - platform_admin / superuser: unrestricted, sees every hospital.
    - Everyone else: only rows belonging to their own Organization.

    Set ``organization_lookup`` on a viewset to the ORM path from its model to
    ``organization.Organization`` (e.g. ``"organization"`` or
    ``"location__organization"``) and call ``self.scope_to_organization(queryset)``
    from ``get_queryset``.

    Always mixed into a real ``APIView`` subclass at the use site, never used
    standalone — ``request`` and ``dispatch`` below come from that other base,
    which is why they're declared for the type checker rather than inherited.
    """

    organization_lookup = "organization"

    if TYPE_CHECKING:
        request: Request

    def dispatch(self, request, *args, **kwargs):
        """Every request handled by a scoped view runs in one transaction.

        The database-level scoping in ``rls.py`` uses ``SET LOCAL``, which only
        applies inside an open transaction and is discarded when it ends. This
        is what keeps a scoped view's queries all seeing the same, correct
        organization for the whole request, and stops the setting leaking into
        whatever request reuses this connection next.
        """
        with transaction.atomic():
            # The real dispatch() comes from whatever APIView subclass this
            # mixin is combined with at the use site — mypy has no way to
            # see that from the mixin alone.
            return super().dispatch(request, *args, **kwargs)  # type: ignore[misc]

    def scope_to_organization(self, queryset):
        user = self.request.user
        if sees_all_organizations(user):
            # Not scoped at the database level either. In practice this path
            # is not expected to be reached from an ordinary hospital-scoped
            # view - a platform admin has no organization and works through
            # Django admin instead (see MyOrganizationView) - so RLS denying
            # everything here, once a non-bypassing role is in front of it, is
            # a safe failure rather than a real regression.
            return queryset
        org_id = user_organization_id(user)
        if org_id is None:
            return queryset.none()
        # Not ``rls.set_current_organization(org_id)`` here: for a JWT-
        # authenticated request (the only real traffic these views see -
        # platform admins use Django admin, not this mixin), the RLS session
        # variable is already set, from the token's own ``org_id`` claim, by
        # ``TenantAwareJWTAuthentication`` before this method ever runs -
        # setting it twice would only cost a second identical query.
        return queryset.filter(**{self.organization_lookup: org_id})


# ---------------------------------------------------------------------------
# Location scoping — the second, nested layer: within one hospital, a
# location-scoped role (Provider / Nurse / Care Manager) only sees records
# belonging to their assigned locations. Hospital admins see every location
# within their own hospital (still bounded by organization scoping above).
# ---------------------------------------------------------------------------

LOCATION_SCOPED_ROLE_CODES = frozenset(
    {
        settings.ROLE_PROVIDER,
        settings.ROLE_CARE_MANAGER,
        settings.ROLE_NURSE,
    },
)

# The three roles that are also field names on Pregnancy. The match is not a
# coincidence to be tidied away - scope_to_assigned_staff relies on the role
# code being spelled exactly like the column it maps to.
CARE_TEAM_ROLE_CODES = frozenset(
    {
        settings.ROLE_PROVIDER,
        settings.ROLE_NURSE,
        settings.ROLE_CARE_MANAGER,
    },
)


def sees_all_locations_in_org(user) -> bool:
    """Hospital admins (and platform admins/superusers) aren't location-restricted."""
    if sees_all_organizations(user):
        return True
    return user_role_code(user) == settings.ROLE_HOSPITAL_ADMIN


def user_location_ids(user):
    if not (user and user.is_authenticated):
        return []
    return list(user.locations.values_list("id", flat=True))


def scope_to_assigned_staff(queryset, request, *, path_prefix: str = ""):
    """``?assigned_to=me`` — a clinician's honest "my patients"/"my alerts"/
    "my worklist", not the whole hospital wearing that label.

    Shared by ``PatientListCreateView``, ``AlertListView`` and the worklist
    view rather than reimplemented per view — it drifted from a single
    original (see ``patients/api/views.py``'s own docstring crediting it)
    into three near-identical copies before being pulled out here.

    ``path_prefix`` is the ORM path from ``queryset``'s model to
    ``Pregnancy``: empty when the queryset already *is* Pregnancy (the
    worklist), ``"pregnancy__"`` for a model with a direct FK to it
    (``Alert``), or ``"pregnancies__"`` for Patient's reverse FK.

    Each clinical role maps to exactly one field on Pregnancy, now that the
    care team is three direct columns (``provider``/``nurse``/
    ``care_manager``) rather than a join table - the role code and the field
    name are deliberately the same string, so this is one lookup rather than
    a branch per role.
    """
    if request.query_params.get("assigned_to") != "me":
        return queryset

    staff = getattr(request.user, "staff", None)
    if staff is None:
        return queryset.none()

    role = request.user.role_code
    if role not in CARE_TEAM_ROLE_CODES:
        # hospital_admin and anyone else: "my X" isn't a concept that applies
        # to them - an empty, honest result rather than silently ignoring the
        # param and returning everyone under a label that would be wrong for
        # this role.
        return queryset.none()

    if path_prefix == "pregnancies__":
        # Review batch 56/57: through the reverse join a woman came out once per
        # pregnancy with this person on it (a re-enrolled mother twice, counted twice
        # by dashboard-kpis), and a past episode made her "mine" while someone else
        # cares for her now. Her ACTIVE pregnancy decides, as for ``?nurse=``.
        pregnancy = apps.get_model("patients", "Pregnancy")
        return queryset.filter(
            pk__in=pregnancy.objects.filter(status=pregnancy.STATUS_ACTIVE, **{role: staff}).values("patient_id")
        )
    return queryset.filter(**{f"{path_prefix}{role}": staff})


class LocationScopedQuerysetMixin(OrganizationScopedQuerysetMixin):
    """Compose organization scoping with a second, narrower location filter."""

    location_lookup = "location"

    def scope_to_locations(self, queryset):
        queryset = self.scope_to_organization(queryset)
        user = self.request.user
        if sees_all_locations_in_org(user):
            return queryset
        if user_role_code(user) in LOCATION_SCOPED_ROLE_CODES:
            return queryset.filter(**{f"{self.location_lookup}__in": user_location_ids(user)})
        return queryset.none()


# ---------------------------------------------------------------------------
# NGO scoping (Phase 10A) -- the NGO tenant's own first layer. An NGO is not a
# hospital: its users have ``User.ngo`` set and ``User.organization`` null, and
# its rows carry an ``ngo`` column (``Device.owner_ngo`` for bands). Postgres
# RLS on ``app.current_ngo_id`` (set from the token's ``ngo_id`` claim by
# ``TenantAwareJWTAuthentication``) is the second, independent layer.
# ---------------------------------------------------------------------------


def user_ngo_id(user):
    if not (user and user.is_authenticated):
        return None
    return getattr(user, "ngo_id", None)


class NgoScopedQuerysetMixin:
    """Filter a queryset to the requesting user's NGO; nobody else sees rows.

    Unlike ``OrganizationScopedQuerysetMixin`` there is no unrestricted branch:
    platform admins review NGOs through the console (its own bypass path), so
    an account without an NGO gets an empty queryset, never every NGO's rows.
    Lookups are scoped first and then fetched, so another NGO's id is a 404.
    """

    ngo_lookup = "ngo"

    if TYPE_CHECKING:
        request: Request

    def dispatch(self, request, *args, **kwargs):
        # SET LOCAL needs an open transaction; see OrganizationScopedQuerysetMixin.
        with transaction.atomic():
            return super().dispatch(request, *args, **kwargs)  # type: ignore[misc]

    def scope_to_ngo(self, queryset):
        ngo_id = user_ngo_id(self.request.user)
        if ngo_id is None:
            return queryset.none()
        return queryset.filter(**{self.ngo_lookup: ngo_id})
