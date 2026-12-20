"""Family member access: inviting, accepting, changing, revoking (Phase 19, P4).

Her consent first: ``family_access`` (D22) is recorded with her first
invitation and checked on every family read; withdrawing it revokes every
grant (``on_consent_changed``, connected in ``apps.py``). Revocation also
signs a ``family_member`` account out everywhere (a patient account following
a relative keeps its own sessions: revoking one grant must not sign her out of
her own app -- the grant itself is checked on every request).
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from momcare_platform.core.common.gating import feature_enabled
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.validators import validate_password_shape
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.consents import current_text_version, has_consent, record_consent
from momcare_platform.core.patients.emergency_contacts import get_contact, owner_for_user
from momcare_platform.core.patients.models import (
    CONSENT_FAMILY_ACCESS,
    CONSENT_FAMILY_ALERTS,
    CONSENT_GRANTED,
    CONSENT_VIA_PATIENT_APP,
    CONSENT_WITHDRAWN,
    Patient,
)
from momcare_platform.core.users import sessions as auth_sessions
from momcare_platform.core.users.models import AuthSession, Role, User
from momcare_platform.modules.pregnancy.family import emails
from momcare_platform.modules.pregnancy.family.models import SCOPE_ALERTS, FamilyAccessGrant
from momcare_platform.modules.pregnancy.family.tokens import family_invite_token_generator

logger = logging.getLogger(__name__)
FEATURE = "family_access"


class FamilyError(Exception):
    def __init__(self, message: str, *, code: str, status: int = 400, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field

    def body(self) -> dict:
        if self.field:
            return {self.field: [str(self)], "code": self.code}
        return {"detail": str(self), "code": self.code}


ADDRESS_NOT_AVAILABLE = (
    "This address cannot be used for family access. Ask them for another email address."  # never says why
)


def her_hospital_id(user):
    """Her hospital (whose switch decides), or None before enrolment."""
    return getattr(user, "organization_id", None)


def _split_name(name: str) -> tuple[str, str]:
    parts = name.strip().split(" ", 1)
    return parts[0][:150], (parts[1] if len(parts) > 1 else "")[:150]


def _account_for_invitation(her, email: str, name: str) -> User:
    """The follower's account: a new passwordless family account, or the
    existing account of that address when it is a family member's or a
    patient's. Anything else (staff, NGO, platform, closed) is refused without
    saying which -- one account has one tenant. Under the bypass: the lookup is
    a platform-wide uniqueness probe and a new account has no tenant."""
    with bypass_rls():
        account = User.objects.filter(email__iexact=email).select_related("role").first()
        if account is None:
            first, last = _split_name(name)
            return User.objects.create_user(
                email=email,
                password=None,
                first_name=first,
                last_name=last,
                role=Role.objects.get(code=settings.ROLE_FAMILY_MEMBER),
                requires_password_reset=True,
                organization=None,
            )
    if account.pk == her.pk:
        raise FamilyError("You cannot invite yourself.", code="invite_self", field="email")
    if not account.is_active or account.role_code not in (settings.ROLE_FAMILY_MEMBER, settings.ROLE_PATIENT):
        raise FamilyError(ADDRESS_NOT_AVAILABLE, code="address_not_available", status=409)
    if account.role_code == settings.ROLE_PATIENT and not account.is_email_verified:
        # An unfinished signup is not yet anybody's account: whoever typed the
        # address may not own it, and her own retry (which replaces an abandoned
        # signup) must not collide with a grant pointing at it.
        raise FamilyError(ADDRESS_NOT_AVAILABLE, code="address_not_available", status=409)
    return account


def _ensure_consent(her, *, given: bool, text_version: str) -> None:
    if has_consent(her, CONSENT_FAMILY_ACCESS):
        return
    if not given:
        raise FamilyError(
            "Agree to share these views with your family first (family_access_consent: true).",
            code="consent_required",
            status=409,
        )
    record_consent(
        purpose=CONSENT_FAMILY_ACCESS,
        status=CONSENT_GRANTED,
        text_version=text_version or current_text_version(CONSENT_FAMILY_ACCESS),
        user=her,
        recorded_by=her,
        recorded_via=CONSENT_VIA_PATIENT_APP,
        note="With her first family invitation.",
    )


def _lock_her(her) -> None:
    with bypass_rls():
        type(her).objects.select_for_update().filter(pk=her.pk).values_list("pk", flat=True).get()


def live_grants(her):
    return FamilyAccessGrant.objects.filter(patient_user=her, status__in=FamilyAccessGrant.LIVE_STATUSES)


@transaction.atomic
def invite(her, data: dict):
    """Her invitation. Returns ``(grant, email_outcome)``."""
    # Her row locked: two invitations at once both counted one below the cap.
    # Under the bypass: before enrolment her own User row is outside every tenant.
    # Locked BEFORE her consent is read (review batch 64): a withdrawal takes
    # the same lock (``on_consent_changed``), so an invitation can no longer
    # pass the consent check, wait out the withdrawal and be created after it.
    _lock_her(her)
    _ensure_consent(
        her, given=bool(data.get("family_access_consent")), text_version=data.get("consent_text_version", "")
    )
    if live_grants(her).count() >= settings.MOMCARE_FAMILY_MAX_GRANTS:
        raise FamilyError(
            f"You can share with at most {settings.MOMCARE_FAMILY_MAX_GRANTS} family members at a time. "
            "Revoke one first.",
            code="too_many",
            status=409,
        )
    name, relation, email = data.get("name") or "", data.get("relation") or "", data.get("email") or ""
    contact = None
    if data.get("emergency_contact"):
        contact = get_contact(owner_for_user(her), data["emergency_contact"])
        if contact is None:
            raise FamilyError(
                "Choose one of your own emergency contacts.", code="unknown_contact", field="emergency_contact"
            )
        name, relation, email = name or contact.name, relation or contact.relation, email or contact.email
    for field, value in (("name", name), ("relation", relation), ("email", email)):
        if not value:
            raise FamilyError("This field is required.", code="required", field=field)
    email = email.strip().lower()
    account = _account_for_invitation(her, email, name)
    try:
        with transaction.atomic():
            grant = FamilyAccessGrant.objects.create(
                patient_user=her,
                family_user=account,
                invite_email=email,
                name=name.strip(),
                relation=relation.strip(),
                emergency_contact=contact,
                scopes=list(dict.fromkeys(data["scopes"])),
                status=FamilyAccessGrant.STATUS_PENDING,
                invited_at=timezone.now(),
            )
    except IntegrityError:
        raise FamilyError(
            "You have already invited this person. Re-send or revoke that invitation instead.",
            code="already_invited",
            status=409,
        ) from None
    return grant, emails.send_invitation(grant)


@transaction.atomic
def resend(grant: FamilyAccessGrant):
    # Her account is read with the grant under the bypass: before enrolment no
    # tenant session can read it (the email greets them with her first name).
    with bypass_rls():
        grant = (
            FamilyAccessGrant.objects.select_for_update(of=("self",)).select_related("patient_user").get(pk=grant.pk)
        )
        if grant.status != FamilyAccessGrant.STATUS_PENDING:
            raise FamilyError("Only an invitation not yet accepted can be re-sent.", code="not_pending", status=409)
        grant.invited_at = timezone.now()  # the older link stops working
        grant.save(update_fields=["invited_at", "updated_at"])
    return grant, emails.send_invitation(grant)


@transaction.atomic
def update(grant: FamilyAccessGrant, data: dict) -> FamilyAccessGrant:
    grant = FamilyAccessGrant.objects.select_for_update().get(pk=grant.pk)
    if not grant.is_live:
        raise FamilyError("This access has been revoked.", code="revoked", status=409)
    fields = []
    if "scopes" in data:
        grant.scopes = list(dict.fromkeys(data["scopes"]))
        fields.append("scopes")
    for field in ("name", "relation"):
        if data.get(field):
            setattr(grant, field, data[field].strip())
            fields.append(field)
    if fields:
        grant.save(update_fields=[*fields, "updated_at"])
    return grant


def _end_follower_sessions(grant: FamilyAccessGrant) -> int:
    """A family account is signed out everywhere; a patient account following
    a relative keeps her own app (the grant check alone refuses her)."""
    account = grant.family_user
    if account.role_code != settings.ROLE_FAMILY_MEMBER:
        return 0
    with bypass_rls():
        return auth_sessions.end_all(account, AuthSession.REVOKED_FAMILY_ACCESS)


@transaction.atomic
def revoke(grant: FamilyAccessGrant, *, by, reason: str = FamilyAccessGrant.REVOKED_BY_HER) -> FamilyAccessGrant:
    # Under the bypass: the follower's account belongs to no tenant, so her
    # hospital session cannot read it -- the join to it (or the lazy read of
    # it) would drop the grant. The row was already found by her own account.
    with bypass_rls():
        grant = (
            FamilyAccessGrant.objects.select_for_update(of=("self",))
            .select_related("family_user__role")
            .get(pk=grant.pk)
        )
        if not grant.is_live:
            return grant
        # Only an accepted grant ever gave access to end. Cancelling an invitation
        # nobody accepted signed out whoever holds that address (maybe following
        # another woman): any patient could sign out any family account she knew.
        was_active = grant.status == FamilyAccessGrant.STATUS_ACTIVE
        grant.status = FamilyAccessGrant.STATUS_REVOKED
        grant.revoked_at = timezone.now()
        grant.revoked_by = by
        grant.revoke_reason = reason
        grant.save(update_fields=["status", "revoked_at", "revoked_by", "revoke_reason", "updated_at"])
        if was_active:
            _end_follower_sessions(grant)
    return grant


def revoke_all(user, *, by, reason: str) -> int:
    """Every live grant she gave, and every one given to her account (closing
    an account ends both sides). Returns how many were revoked."""
    from django.db.models import Q  # noqa: PLC0415

    count = 0
    for grant in FamilyAccessGrant.objects.filter(
        Q(patient_user=user) | Q(family_user=user), status__in=FamilyAccessGrant.LIVE_STATUSES
    ):
        revoke(grant, by=by, reason=reason)
        count += 1
    return count


def on_consent_changed(sender, consent, previous_status: str, **kwargs) -> None:
    """Withdrawing ``family_access`` revokes every grant she gave (design X5)."""
    if consent.purpose != CONSENT_FAMILY_ACCESS or consent.status != CONSENT_WITHDRAWN:
        return
    with bypass_rls():
        user = consent.user
        if user is None and consent.patient_id:
            user = Patient.objects.filter(pk=consent.patient_id).values_list("user", flat=True).first()
            user = User.objects.filter(pk=user).first() if user else None
    if user is None:
        return
    # The invitation's lock (review batch 64): an invitation in flight is
    # either refused by the withdrawn consent or committed first and revoked here.
    _lock_her(user)
    for grant in FamilyAccessGrant.objects.filter(patient_user=user, status__in=FamilyAccessGrant.LIVE_STATUSES):
        revoke(grant, by=consent.recorded_by, reason=FamilyAccessGrant.REVOKED_CONSENT_WITHDRAWN)


# ── The invitation link ───────────────────────────────────────────────────────

INVALID_LINK = "This invitation is not valid or has expired. Ask her to send it again."


def grant_for_link(invitation, token) -> FamilyAccessGrant:
    """The pending grant this link opens, or ``FamilyError`` (one message for
    unknown, used, revoked, expired and tampered: the outside learns nothing)."""
    try:
        grant = (
            FamilyAccessGrant.objects.select_related("patient_user", "family_user__role")
            .filter(pk=invitation, status=FamilyAccessGrant.STATUS_PENDING)
            .first()
        )
    except ValueError, DjangoValidationError:
        grant = None
    if grant is None or not family_invite_token_generator.check_token(grant, token):
        raise FamilyError(INVALID_LINK, code="invalid_invitation", status=404)
    # The invitation's own lifetime too, not only the token's: a token minted
    # later for an old invitation must not revive it.
    if grant.effective_status == FamilyAccessGrant.STATUS_EXPIRED:
        raise FamilyError(INVALID_LINK, code="invalid_invitation", status=404)
    if not grant.patient_user.is_active or not has_consent(grant.patient_user, CONSENT_FAMILY_ACCESS):
        raise FamilyError(INVALID_LINK, code="invalid_invitation", status=404)
    # A family account suspended since the invitation (review batch 64): the
    # link set a password on it and told her it was accepted.
    if not grant.family_user.is_active:
        raise FamilyError(INVALID_LINK, code="invalid_invitation", status=404)
    return grant


def needs_password(account: User) -> bool:
    return not account.has_usable_password()


def link_summary(grant: FamilyAccessGrant) -> dict:
    account = grant.family_user
    local, _, domain = account.email.partition("@")
    return {
        "valid": True,
        "inviter_first_name": grant.patient_user.first_name,
        "name": grant.name,
        "relation": grant.relation,
        "scopes": list(grant.scopes),
        "email": f"{local[:2]}***@{domain}",
        "needs_password": needs_password(account),
        "expires_at": grant.invite_expires_at,
    }


@transaction.atomic
def accept(invitation, token, *, new_password: str | None, request_user) -> FamilyAccessGrant:
    """Accept her invitation.

    - A new (passwordless) family account chooses its password here: the link
      proves the address, so the email is verified too.
    - An account that already has a password (a family member following
      someone else, or a patient) must be signed in as itself: the link alone
      never links an existing account to her record.
    """
    with bypass_rls():
        grant = grant_for_link(invitation, token)
        # Both accounts read here, inside the bypass: the caller has no tenant
        # (or another one), and her name is used after it ends.
        grant = (
            FamilyAccessGrant.objects.select_for_update(of=("self",))
            .select_related("patient_user", "family_user__role")
            .get(pk=grant.pk)
        )
        if grant.status != FamilyAccessGrant.STATUS_PENDING:
            raise FamilyError(INVALID_LINK, code="invalid_invitation", status=404)
        account = grant.family_user
        if needs_password(account):
            if not new_password:
                raise FamilyError("Choose a password.", code="password_required", field="new_password")
            try:
                validate_password_shape(new_password)
                validate_password(new_password, user=account)
            except DjangoValidationError as exc:
                raise FamilyError(" ".join(exc.messages), code="weak_password", field="new_password") from None
            account.set_password(new_password)
            account.requires_password_reset = False
            account.is_email_verified = True
            account.save(update_fields=["password", "requires_password_reset", "is_email_verified", "updated_at"])
        else:
            if new_password:
                raise FamilyError(
                    "This address already has a MomCare password. Sign in, then accept without a new password.",
                    code="password_not_allowed",
                    field="new_password",
                )
            if getattr(request_user, "pk", None) != account.pk:
                raise FamilyError(
                    "Sign in with the invited address first, then accept the invitation.",
                    code="sign_in_required",
                    status=403,
                )
        grant.status = FamilyAccessGrant.STATUS_ACTIVE
        grant.accepted_at = timezone.now()
        grant.save(update_fields=["status", "accepted_at", "updated_at"])
    notify(
        [grant.patient_user],
        notification_type=Notification.TYPE_FAMILY_INVITE_ACCEPTED,
        text=f"{grant.name} accepted your invitation and can now follow your pregnancy.",
        target_kind=Notification.TARGET_FAMILY_GRANT,
        target_id=grant.pk,
    )
    return grant


# ── Reading (the family side) ─────────────────────────────────────────────────


def grant_is_open(grant: FamilyAccessGrant) -> bool:
    """An active grant, her account active, her consent granted -- else the
    family side sees nothing (404)."""
    return (
        grant.status == FamilyAccessGrant.STATUS_ACTIVE
        and grant.patient_user.is_active
        and has_consent(grant.patient_user, CONSENT_FAMILY_ACCESS)
    )


def viewer_grants(viewer):
    """The active grants this account holds (under the bypass: they name another
    woman's account; filtered on the viewer)."""
    with bypass_rls():
        return [
            g
            for g in FamilyAccessGrant.objects.filter(family_user=viewer, status=FamilyAccessGrant.STATUS_ACTIVE)
            .select_related("patient_user")
            .order_by("created_at")
            if grant_is_open(g)
        ]


def viewer_grant(viewer, grant_id) -> FamilyAccessGrant | None:
    """One of the viewer's open grants, or None (another account's grant, a
    revoked one, a withdrawn consent: all the same 404)."""
    with bypass_rls():
        try:
            grant = (
                FamilyAccessGrant.objects.filter(
                    pk=grant_id, family_user=viewer, status=FamilyAccessGrant.STATUS_ACTIVE
                )
                .select_related("patient_user")
                .first()
            )
        except ValueError, DjangoValidationError:
            return None
        return grant if grant is not None and grant_is_open(grant) else None


# ── In-app notice on a High alert (design P4) ────────────────────────────────


def notify_followers_of_alert(alert) -> int:
    """A family member with the ``alerts`` view, while she has BOTH
    ``family_access`` and ``family_alerts`` consent, gets an in-app notice
    when a High alert is raised (or worsens to High). Never for a
    mental-health alert (design X2). Agreed words only: her first name and
    "her care team has been told". The Phase 7 email is unchanged."""
    from momcare_platform.modules.pregnancy.alerts.models import Alert  # noqa: PLC0415

    if alert.level != Alert.LEVEL_HIGH or alert.source == Alert.SOURCE_MENTAL_HEALTH:
        return 0
    patient = alert.pregnancy.patient
    with bypass_rls():
        her = User.objects.filter(pk=patient.user_id).first() if patient.user_id else None
    if her is None or not feature_enabled(FEATURE, patient.organization_id):
        return 0
    if not (has_consent(her, CONSENT_FAMILY_ACCESS) and has_consent(her, CONSENT_FAMILY_ALERTS)):
        return 0
    with bypass_rls():
        grants = [
            g
            for g in FamilyAccessGrant.objects.filter(
                patient_user=her, status=FamilyAccessGrant.STATUS_ACTIVE
            ).select_related("family_user")
            if SCOPE_ALERTS in (g.scopes or []) and g.family_user.is_active
        ]
    for grant in grants:
        notify(
            [grant.family_user],
            notification_type=Notification.TYPE_FAMILY_ALERT,
            text=f"{patient.first_name}'s care team received an urgent alert. Please contact her or her care team.",
            target_kind=Notification.TARGET_FAMILY_GRANT,
            target_id=grant.pk,
        )
    return len(grants)
