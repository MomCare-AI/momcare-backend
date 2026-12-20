"""The rules for a platform admin's decision on an NGO (Phase 10A).

One place, called by the platform console; the table mirrors the frontend's
``NGO_TRANSITIONS`` in ``platformAdminRepository.ts`` exactly:

    pending      -> start_review -> under_review
    under_review -> approve      -> verified   (both required documents verified)
    under_review -> reject       -> rejected
    verified     -> suspend      -> suspended
    suspended    -> reactivate   -> verified
    rejected     -> (nothing: the NGO applies again)

``reject`` and ``suspend`` need a written reason. Documents are verified or
rejected one by one, only while the application is under review (a rejection
needs a reason). "Request more information" is allowed while pending or under
review. Every real change writes one ``PlatformAuditLog`` row and sends one
email; approval creates the NGO admin account from the representative,
passwordless, with an invitation link (the staff-invite pattern).
"""

from __future__ import annotations

import importlib

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common.mail import EmailOutcome
from momcare_platform.core.common.time_zones import timezone_for_country
from momcare_platform.core.ngo import emails
from momcare_platform.core.ngo.models import Ngo, NgoDocument, NgoInfoRequest
from momcare_platform.core.platform_admin import audit
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users.models import Role, User

START_REVIEW = "start_review"
APPROVE = "approve"
REJECT = "reject"
SUSPEND = "suspend"
REACTIVATE = "reactivate"
ACTIONS = (START_REVIEW, APPROVE, REJECT, SUSPEND, REACTIVATE)

TRANSITIONS: dict[str, dict[str, str]] = {
    Ngo.STATUS_PENDING: {START_REVIEW: Ngo.STATUS_UNDER_REVIEW},
    Ngo.STATUS_UNDER_REVIEW: {APPROVE: Ngo.STATUS_VERIFIED, REJECT: Ngo.STATUS_REJECTED},
    Ngo.STATUS_VERIFIED: {SUSPEND: Ngo.STATUS_SUSPENDED},
    Ngo.STATUS_SUSPENDED: {REACTIVATE: Ngo.STATUS_VERIFIED},
    Ngo.STATUS_REJECTED: {},
}
REASON_REQUIRED = frozenset({REJECT, SUSPEND})
NOTE_MAX_LENGTH = 2000
INFO_REQUEST_STATUSES = (Ngo.STATUS_PENDING, Ngo.STATUS_UNDER_REVIEW)

_PAST = {
    START_REVIEW: "put under review",
    APPROVE: "verified",
    REJECT: "rejected",
    SUSPEND: "suspended",
    REACTIVATE: "reactivated",
}


class NgoReviewRefused(Exception):
    """Not allowed; the message is safe to show the reviewer."""

    def __init__(self, message: str, code: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def available_actions(status: str) -> list[str]:
    return list(TRANSITIONS.get(status, {}))


def _clean(note: str) -> str:
    cleaned = (note or "").strip()
    if len(cleaned) > NOTE_MAX_LENGTH:
        raise NgoReviewRefused(f"Keep the note under {NOTE_MAX_LENGTH} characters.", "note_too_long")
    return cleaned


def unverified_required_documents(ngo: Ngo) -> list[str]:
    verified = set(
        ngo.documents.filter(status=NgoDocument.STATUS_VERIFIED).values_list("doc_type", flat=True),
    )
    return [t for t in NgoDocument.REQUIRED_TYPES if t not in verified]


def check(ngo: Ngo, action: str, note: str = "") -> tuple[str, str]:
    if action not in ACTIONS:
        raise NgoReviewRefused(f"Unknown action: {action}.", "invalid_action")
    target = TRANSITIONS.get(ngo.status, {}).get(action)
    if target is None:
        label = ngo.get_status_display().lower()
        raise NgoReviewRefused(f"An application that is {label} cannot be {_PAST[action]}.", "invalid_transition")
    cleaned = _clean(note)
    if action in REASON_REQUIRED and not cleaned:
        raise NgoReviewRefused("Give a reason for this decision.", "reason_required")
    if action == APPROVE and unverified_required_documents(ngo):
        raise NgoReviewRefused(
            "Verify the registration certificate and the authorization letter before verifying this NGO.",
            "documents_not_verified",
        )
    return target, cleaned


def _record(ngo: Ngo, action: str, *, by, note: str, request, metadata: dict) -> None:
    audit.record(
        actor=by,
        action=f"ngo.{action}",
        target_type=PlatformAuditLog.TARGET_NGO,
        target_id=ngo.pk,
        target_label=ngo.name,
        note=note,
        metadata=metadata,
        request=request,
    )


def _create_admin_account(ngo: Ngo) -> User:
    """The representative becomes the NGO's first admin: passwordless, must
    choose a password through the emailed link (nobody else ever knows it)."""
    email = ngo.rep_email.strip().lower()
    if User.objects.filter(email__iexact=email).exists():
        raise NgoReviewRefused(
            "The representative's email already belongs to another MomCare account. "
            "Ask the NGO for a different address before verifying it.",
            "admin_email_taken",
            status=409,
        )
    first, _, last = ngo.rep_name.strip().partition(" ")
    user = User.objects.create_user(
        email=email,
        password=None,
        first_name=first[:60],
        last_name=last.strip()[:60],
        role=Role.objects.get(code=settings.ROLE_NGO_ADMIN),
        ngo=ngo,
        timezone=timezone_for_country(ngo.country_code) or "UTC",
        requires_password_reset=True,
    )
    return user


def decide(ngo: Ngo, action: str, *, by, note: str = "", request=None) -> dict:
    """Make one decision. Returns ``{"from_status", "to_status", "email_status",
    "admin_user"}``. Raises ``NgoReviewRefused``. The row is locked, so two
    reviewers pressing different buttons cannot both act on one status."""
    admin_user = None
    with transaction.atomic():
        locked = Ngo.objects.select_for_update().get(pk=ngo.pk)
        target, cleaned = check(locked, action, note)
        previous = locked.status
        now = timezone.now()
        locked.status = target
        locked.reviewed_at = now
        locked.reviewed_by = by
        # Always this decision's reason, never a stale one carried over.
        locked.status_reason = cleaned if action in REASON_REQUIRED else ""
        fields = ["status", "reviewed_at", "reviewed_by", "status_reason", "updated_at"]
        if action == APPROVE:
            admin_user = locked.admin_user or _create_admin_account(locked)
            locked.admin_user = admin_user
            locked.verified_at = now
            fields += ["admin_user", "verified_at"]
        locked.save(update_fields=fields)

        if action == START_REVIEW:
            outcome = emails.send_review_started(locked)
        elif action == APPROVE:
            assert admin_user is not None  # noqa: S101 - set just above
            outcome = emails.send_verified(locked, admin_user, emails.invite_url(admin_user))
        elif action == REJECT:
            outcome = emails.send_rejected(locked, cleaned)
        elif action == SUSPEND:
            outcome = emails.send_suspended(locked, cleaned)
            # Review batch 66: a suspended NGO cannot sign in, so the emergencies
            # it owns would sit with nobody able to dispatch while its access to
            # her location stayed live. They go back to the hospital (core never
            # imports modules).
            importlib.import_module("momcare_platform.modules.pregnancy.emergencies.services").release_suspended_ngo(
                locked.pk
            )
        else:
            outcome = emails.send_reactivated(locked, cleaned)
        _record(
            locked,
            action,
            by=by,
            note=cleaned,
            request=request,
            metadata={
                "from_status": previous,
                "to_status": target,
                "email_status": EmailOutcome(outcome).value,
                **({"admin_user_id": str(admin_user.pk)} if admin_user else {}),
            },
        )
    ngo.refresh_from_db()
    return {"from_status": previous, "to_status": target, "email_status": outcome.value, "admin_user": admin_user}


def decide_document(ngo: Ngo, document: NgoDocument, verified: bool, *, by, reason: str = "", request=None):
    with transaction.atomic():
        locked = Ngo.objects.select_for_update().get(pk=ngo.pk)
        if locked.status != Ngo.STATUS_UNDER_REVIEW:
            raise NgoReviewRefused("Start the review before checking documents.", "review_not_started")
        cleaned = _clean(reason)
        if not verified and not cleaned:
            raise NgoReviewRefused("Give a reason for rejecting this document.", "reason_required")
        target = NgoDocument.STATUS_VERIFIED if verified else NgoDocument.STATUS_REJECTED
        previous = document.status
        document.status = target
        document.rejection_reason = "" if verified else cleaned
        document.reviewed_at = timezone.now()
        document.reviewed_by = by
        document.save(update_fields=["status", "rejection_reason", "reviewed_at", "reviewed_by", "updated_at"])
        _record(
            locked,
            "document_verify" if verified else "document_reject",
            by=by,
            note=cleaned,
            request=request,
            metadata={
                "document_id": str(document.pk),
                "doc_type": document.doc_type,
                "from_status": previous,
                "to_status": target,
            },
        )
    return document


def request_info(ngo: Ngo, message: str, *, by, request=None) -> NgoInfoRequest:
    with transaction.atomic():
        locked = Ngo.objects.select_for_update().get(pk=ngo.pk)
        if locked.status not in INFO_REQUEST_STATUSES:
            raise NgoReviewRefused("Information can only be requested during review.", "invalid_transition")
        cleaned = _clean(message)
        if not cleaned:
            raise NgoReviewRefused("Write what information you need.", "message_required")
        outcome = emails.send_info_requested(locked, cleaned)
        row = NgoInfoRequest.objects.create(
            ngo=locked, message=cleaned, requested_by=by, email_status=EmailOutcome(outcome).value
        )
        _record(
            locked,
            "request_info",
            by=by,
            note=cleaned,
            request=request,
            metadata={"info_request_id": str(row.pk), "email_status": row.email_status},
        )
    return row
