"""NGO application, members and service areas (Phase 10A)."""

from __future__ import annotations

import re

from django.conf import settings
from django.db import transaction

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.time_zones import timezone_for_country
from momcare_platform.core.ngo import emails
from momcare_platform.core.ngo.models import Ngo, NgoDocument, NgoServiceArea
from momcare_platform.core.users import sessions as auth_sessions
from momcare_platform.core.users.models import AuthSession, Role, User


class NgoError(Exception):
    """A refused request; the message is safe to show. ``status`` is the HTTP
    status the API answers with."""

    def __init__(self, message: str, code: str, status: int = 400, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field


# ── The public application ──────────────────────────────────────────────────

# Statuses in which an application is still "live": a second application with
# the same registration number is refused while one of these exists.
LIVE_STATUSES = (Ngo.STATUS_PENDING, Ngo.STATUS_UNDER_REVIEW, Ngo.STATUS_VERIFIED, Ngo.STATUS_SUSPENDED)


def _band_code(name: str) -> str:
    """Initials of the name (2-4 letters), made unique with a number."""
    words = re.findall(r"[A-Za-z]+", name)
    base = "".join(w[0] for w in words[:4]).upper() or "NGO"
    if len(base) < 2:
        base = (words[0][:3].upper() if words else "NGO") or "NGO"
    candidate, n = base, 1
    while Ngo.objects.filter(band_code=candidate).exists():
        n += 1
        candidate = f"{base}{n}"[:8]
    return candidate


def submit_application(data: dict, documents: dict, service_areas: list[dict]) -> Ngo:
    """Create a pending application with its documents and service areas.

    Runs under the bypass: there is no tenant yet, and the uniqueness checks
    (an account with the representative's email; a live application with the
    same registration number) must see across every NGO and account. One block,
    so a refused file refuses the whole application.
    """
    from momcare_platform.core.media import services as media_services  # noqa: PLC0415
    from momcare_platform.core.media.models import MediaAsset  # noqa: PLC0415
    from momcare_platform.core.media.validation import UploadRejected  # noqa: PLC0415

    with bypass_rls():
        if User.objects.filter(email__iexact=data["rep_email"]).exists():
            raise NgoError(
                "This email already belongs to a MomCare account. Use the representative's own work address.",
                "email_in_use",
                field="rep_email",
            )
        duplicate = Ngo.objects.filter(
            registration_number__iexact=data["registration_number"],
            registration_authority=data["registration_authority"],
            status__in=LIVE_STATUSES,
        ).exists()
        if duplicate:
            raise NgoError(
                "An application with this registration number is already with MomCare.",
                "duplicate_application",
                status=409,
                field="registration_number",
            )
        ngo = Ngo.objects.create(band_code=_band_code(data["name"]), **data)
        for doc_type, uploaded in documents.items():
            try:
                asset = media_services.store_upload(
                    uploaded,
                    category=MediaAsset.CATEGORY_NGO_DOCUMENT,
                    purpose=MediaAsset.PURPOSE_RECORD,
                    uploaded_by=None,
                    description=dict(NgoDocument.TYPE_CHOICES)[doc_type],
                    attached=True,
                )
            except UploadRejected as exc:
                raise NgoError(str(exc), exc.code, field=doc_type) from exc
            NgoDocument.objects.create(ngo=ngo, doc_type=doc_type, asset=asset)
        for area in service_areas:
            NgoServiceArea.objects.create(ngo=ngo, **area)
    emails.send_application_received(ngo)
    return ngo


# ── Members ─────────────────────────────────────────────────────────────────

# Phase 21: a field worker is one of the NGO's people too (NGO_TENANT_ROLE_CODES),
# though never a portal user.
MEMBER_ROLES = (settings.ROLE_NGO_ADMIN, settings.ROLE_NGO_COORDINATOR, settings.ROLE_NGO_FIELD_WORKER)


def invite_member(ngo: Ngo, *, email: str, first_name: str, last_name: str, phone: str | None, role_code: str) -> User:
    """A passwordless account in this NGO; the invitation link is the only way
    in (the staff-invite pattern: nobody else ever knows the password)."""
    if role_code not in MEMBER_ROLES:
        raise NgoError("Choose ngo_admin, ngo_coordinator or ngo_field_worker.", "invalid_role", field="role")
    email = email.strip().lower()
    phone = (phone or "").strip() or None  # User.phone is unique: blank is NULL
    # Account emails and phones are unique across every tenant; checking needs
    # to see them all. Only the yes/no answer leaves the bypass.
    with bypass_rls():
        if User.objects.filter(email__iexact=email).exists():
            raise NgoError("This email already belongs to a MomCare account.", "email_in_use", field="email")
        if phone and User.objects.filter(phone=phone).exists():
            raise NgoError("This phone number already belongs to a MomCare account.", "phone_in_use", field="phone")
    return User.objects.create_user(
        email=email,
        password=None,
        first_name=first_name,
        last_name=last_name,
        phone=phone,
        role=Role.objects.get(code=role_code),
        ngo=ngo,
        # The NGO's own zone (a one-zone country), as a hospital's at sign-up:
        # in UTC every date a Lahore coordinator read was five hours off.
        timezone=timezone_for_country(ngo.country_code) or "UTC",
        requires_password_reset=True,
    )


def _guard_member_change(member: User, by: User) -> None:
    if member.pk == by.pk:
        raise NgoError("You cannot deactivate your own account.", "own_account", status=403)


@transaction.atomic
def deactivate_member(member: User, *, by: User) -> int:
    """Turn the account off and sign it out everywhere. Only an NGO admin can
    do this, never to their own account -- so the NGO always keeps the active
    admin making the change."""
    _guard_member_change(member, by)
    if not member.is_active:
        raise NgoError("This member is already deactivated.", "already_deactivated")
    member.is_active = False
    member.save(update_fields=["is_active", "updated_at"])
    return auth_sessions.end_all(member, AuthSession.REVOKED_ACCOUNT_SUSPENDED)


@transaction.atomic
def reactivate_member(member: User) -> None:
    if member.is_active:
        raise NgoError("This member is already active.", "already_active")
    from momcare_platform.core.platform_admin.services import suspended_by_platform  # noqa: PLC0415

    if suspended_by_platform(member):
        raise NgoError(
            "MomCare suspended this account. Contact MomCare support to have it reactivated.",
            "suspended_by_platform",
            status=409,
        )
    member.is_active = True
    member.save(update_fields=["is_active", "updated_at"])


# ── Service areas ───────────────────────────────────────────────────────────


def add_service_area(ngo: Ngo, *, country_code: str, admin1, admin2=None) -> NgoServiceArea:
    exists = NgoServiceArea.objects.filter(ngo=ngo, admin1=admin1, admin2=admin2, is_active=True).exists()
    if exists:
        raise NgoError("This area is already on your list.", "duplicate_area", status=409)
    return NgoServiceArea.objects.create(ngo=ngo, country_code=country_code, admin1=admin1, admin2=admin2)


def remove_service_area(area: NgoServiceArea, *, by) -> NgoServiceArea:
    area.deactivate(by=by, reason="Removed by the NGO")
    return area


def covering_ngos(*, admin1_id, admin2_id=None):
    """Verified NGOs that work in this area: a province-wide row, or the exact
    district. Used to route band applications (and, in 10B, emergencies)."""
    from django.db.models import Q  # noqa: PLC0415

    area = Q(service_areas__admin1_id=admin1_id, service_areas__admin2__isnull=True)
    if admin2_id:
        area |= Q(service_areas__admin2_id=admin2_id)
    return (
        Ngo.objects.filter(status=Ngo.STATUS_VERIFIED)
        .filter(area, service_areas__is_active=True)
        .distinct()
        .order_by("name")
    )
