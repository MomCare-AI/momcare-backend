"""Her request to close her account, and the decision on it (Phase 13).

She asks (``request_closure``); her hospital's administrator -- or, if no
hospital ever had her, a platform admin -- completes or rejects it. Completing
removes the **login**, never the record:

- the account is deactivated, every session ends (refresh tokens blacklisted,
  access tokens refused on the next request) and the password is made unusable;
- the identifiers on the *account* are minimised: e-mail replaced by an
  address that cannot receive mail, name, phone, date of birth and address
  cleared, her ``PatientProfile`` (identity for join requests) cleared, her
  still-pending join requests withdrawn, the emergency contacts on her account
  (not on a hospital record) deactivated;
- her clinical record -- ``Patient``, pregnancies, readings, risk, alerts,
  care plans, documents, lab results, consents -- is **retained** unchanged:
  it is the hospital's medical record, and records are never deleted
  (CLAUDE.md). ``Patient`` keeps its own copy of her name for that reason.

Every step writes an ``AuditLog`` row (resource ``account-closure``); a
platform admin's decision also writes ``PlatformAuditLog``.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.contrib.auth.hashers import make_password
from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.media import services as media_services
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.organization.models import AuditLog
from momcare_platform.core.patients.models import EmergencyContact, PatientJoinRequest, PatientProfile
from momcare_platform.core.users import sessions as auth_sessions
from momcare_platform.core.users.models import AuthSession
from momcare_platform.modules.pregnancy.privacy.models import AccountClosureRequest, PatientDataExport

AUDIT_RESOURCE = "account-closure"
CLOSED_EMAIL_DOMAIN = "closed.momcare.invalid"  # .invalid never resolves (RFC 2606)
CLEARED_USER_FIELDS = [
    "first_name",
    "last_name",
    "phone",
    "date_of_birth",
    "avatar",
    "address_line1",
    "address_line2",
    "city",
    "state",
    "postal_code",
    "admin1",
    "admin2",
    "username",
]


@dataclass
class ClosureError(Exception):
    detail: str
    status: int = 400
    code: str = ""

    def __str__(self) -> str:
        return self.detail


def audit(*, user, closure_id, action: str, request=None, resource: str = AUDIT_RESOURCE) -> None:
    """Written under the bypass: a pre-enrolment request has no hospital, and
    the row records an action, it reads nothing."""
    with bypass_rls():
        AuditLog.objects.create(
            user=user,
            action=action,
            resource=resource,
            resource_id=str(closure_id),
            ip_address=_client_ip(request),
            endpoint=(request.path if request is not None else "")[:255],
        )


def _client_ip(request) -> str | None:
    from momcare_platform.core.common.net import client_ip  # noqa: PLC0415

    return client_ip(request)


def request_closure(user, *, reason: str = "", request=None) -> AccountClosureRequest:
    with bypass_rls():
        if AccountClosureRequest.objects.filter(user=user, status=AccountClosureRequest.STATUS_PENDING).exists():
            raise ClosureError(
                "You have already asked to close your account; it is waiting for a decision.",
                status=409,
                code="already_pending",
            )
        closure = AccountClosureRequest.objects.create(
            user=user, organization_id=user.organization_id, reason=(reason or "").strip()
        )
    audit(user=user, closure_id=closure.pk, action=AuditLog.ACTION_CREATE, request=request)
    return closure


def _minimise_account(user) -> dict:
    user.email = f"closed-{user.pk.hex}@{CLOSED_EMAIL_DOMAIN}"
    for field in CLEARED_USER_FIELDS:
        model_field = user._meta.get_field(field)
        setattr(user, field if not model_field.is_relation else f"{field}_id", None if model_field.null else "")
    user.country = ""
    user.country_code = ""
    user.is_active = False
    user.is_email_verified = False
    user.requires_password_reset = False
    user.password = make_password(None)  # unusable: no password signs in again
    user.save()
    profile_cleared = PatientProfile.objects.filter(user=user).update(
        national_id=None,
        emergency_contact_name="",
        emergency_contact_phone="",
        emergency_contact_relation="",
        emergency_contact_email="",
        updated_at=timezone.now(),
    )
    withdrawn = PatientJoinRequest.objects.filter(user=user, status=PatientJoinRequest.STATUS_PENDING).update(
        status=PatientJoinRequest.STATUS_WITHDRAWN, updated_at=timezone.now()
    )
    # Contacts on her *account* (before any hospital had her). Contacts on a
    # hospital record stay with that record.
    contacts = EmergencyContact.objects.filter(user=user, patient__isnull=True, is_active=True).update(
        is_active=False, updated_at=timezone.now()
    )
    # Her own uploads that no hospital holds (her ID card for her profile, her
    # data export): the scan carries her national ID and its OCR text her name
    # and number, so they go with the account -- bytes and extracted text.
    # Documents on a hospital record stay with that record.
    own_files = list(
        MediaAsset.objects.filter(owner=user, organization__isnull=True, patient__isnull=True, is_deleted=False)
    )
    # Review batch 56: her data exports were never found by that query -- the export
    # is stored without an owner (``store_generated`` stamps ``uploaded_by``) -- so
    # the file of everything she sees in the app stayed until it expired. An export
    # still waiting is ended too: the worker refuses a closed account.
    exports = PatientDataExport.objects.filter(user=user)
    own_files += [
        asset
        for asset in MediaAsset.objects.filter(
            pk__in=exports.filter(asset__isnull=False).values("asset_id"), is_deleted=False
        )
        if asset not in own_files
    ]
    exports.filter(status__in=PatientDataExport.LIVE_STATUSES).update(
        status=PatientDataExport.STATUS_FAILED,
        error="This account was closed.",
        finished_at=timezone.now(),
        updated_at=timezone.now(),
    )
    for asset in own_files:
        media_services.soft_delete(asset, remove_now=True)
    # The identity snapshot she sent to hospitals that never enrolled her. An
    # approved request is the enrolling hospital's record and stays.
    drafts_cleared = (
        PatientJoinRequest.objects.filter(user=user)
        .exclude(status=PatientJoinRequest.STATUS_APPROVED)
        .exclude(draft={})
        .update(draft={}, updated_at=timezone.now())
    )
    return {
        "account_fields_cleared": [*CLEARED_USER_FIELDS, "country", "email_replaced"],
        "profile_cleared": bool(profile_cleared),
        "join_requests_withdrawn": withdrawn,
        "account_contacts_deactivated": contacts,
        "own_files_removed": len(own_files),
        "join_request_snapshots_cleared": drafts_cleared,
    }


_ANY = object()


def _still_in_scope(closure: AccountClosureRequest, expected_organization_id) -> None:
    """The caller found the request in its own scope (its hospital, or the
    console's no-hospital list); an enrolment or a transfer may have moved it
    since. Re-checked under the lock: the console once closed the account of a
    woman a hospital had just enrolled."""
    if expected_organization_id is not _ANY and closure.organization_id != expected_organization_id:
        raise ClosureError("Request not found.", status=404, code="not_found")


def complete_closure(
    closure_id, *, by, note: str = "", request=None, expected_organization_id=_ANY
) -> AccountClosureRequest:
    """Close the account. The caller has already found ``closure_id`` in its
    own scope (the hospital's, or the console's no-hospital list)."""
    with transaction.atomic(), bypass_rls():
        closure = AccountClosureRequest.objects.select_for_update().select_related("user").get(pk=closure_id)
        _still_in_scope(closure, expected_organization_id)
        if closure.status != AccountClosureRequest.STATUS_PENDING:
            raise ClosureError("This request has already been decided.", status=409, code="already_decided")
        user = closure.user
        sessions_ended = auth_sessions.end_all(user, AuthSession.REVOKED_ACCOUNT_SUSPENDED)
        # Phase 19: every family grant she gave (and any she held) ends with her
        # account; a family account is signed out.
        from momcare_platform.modules.pregnancy.family.models import FamilyAccessGrant  # noqa: PLC0415
        from momcare_platform.modules.pregnancy.family.services import revoke_all  # noqa: PLC0415

        grants_revoked = revoke_all(user, by=by, reason=FamilyAccessGrant.REVOKED_ACCOUNT_CLOSED)
        # Review batch 65: her booked visits are cancelled with her account
        # (the slots stayed held and her clinician was still reminded).
        from momcare_platform.core.patients.models import Patient  # noqa: PLC0415
        from momcare_platform.modules.pregnancy.appointments.services import (  # noqa: PLC0415
            cancel_upcoming_for_patient,
        )
        from momcare_platform.modules.pregnancy.community.models import CommunityMember  # noqa: PLC0415

        appointments_cancelled = sum(
            cancel_upcoming_for_patient(patient, reason="Cancelled: her account was closed.")
            for patient in Patient.objects.filter(user=user)
        )
        # Phase 21: the NGO records she linked are unlinked from the closed
        # account (the NGO's own record of her stays the NGO's, under her
        # NGO-side consent).
        community_unlinked = CommunityMember.objects.filter(user=user).update(
            user=None, linked_at=None, updated_at=timezone.now()
        )
        summary = {
            "sessions_ended": sessions_ended,
            **_minimise_account(user),
            "family_grants_revoked": grants_revoked,
            "community_records_unlinked": community_unlinked,
            "appointments_cancelled": appointments_cancelled,
            "clinical_record": "retained",
        }
        closure.status = AccountClosureRequest.STATUS_COMPLETED
        closure.decided_by = by
        closure.decided_at = timezone.now()
        closure.decision_note = (note or "").strip()[:500]
        closure.summary = summary
        closure.save()
    audit(user=by, closure_id=closure.pk, action=AuditLog.ACTION_UPDATE, request=request)
    return closure


def reject_closure(
    closure_id, *, by, reason: str, request=None, expected_organization_id=_ANY
) -> AccountClosureRequest:
    cleaned = (reason or "").strip()
    if not cleaned:
        raise ClosureError("Give a reason: she reads it in the app.", code="reason_required")
    with transaction.atomic(), bypass_rls():
        closure = AccountClosureRequest.objects.select_for_update().get(pk=closure_id)
        _still_in_scope(closure, expected_organization_id)
        if closure.status != AccountClosureRequest.STATUS_PENDING:
            raise ClosureError("This request has already been decided.", status=409, code="already_decided")
        closure.status = AccountClosureRequest.STATUS_REJECTED
        closure.decided_by = by
        closure.decided_at = timezone.now()
        closure.decision_note = cleaned[:500]
        closure.save()
    audit(user=by, closure_id=closure.pk, action=AuditLog.ACTION_UPDATE, request=request)
    return closure
