"""What the platform admin can do (Phase 9), one function per action.

Every function here makes the change *and* writes the ``PlatformAuditLog``
row, so the console API and Django admin leave the same trail. The hospital
rules (which transitions, which need a reason) are in
``organization/review.py``; this module adds the audit trail around them.

User governance never touches a password (AGENTS.md): "force a password
reset" emails the owner a reset link and signs them out everywhere; it does
not change, clear or set the password.
"""

from __future__ import annotations

from django.conf import settings
from django.db import transaction

from momcare_platform.core.organization import review
from momcare_platform.core.organization.models import OrganizationDeactivationRequest, OrganizationDecision
from momcare_platform.core.organization.services import approve_deactivation_request, dismiss_deactivation_request
from momcare_platform.core.platform_admin import audit
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users import sessions as auth_sessions
from momcare_platform.core.users.models import AuthSession
from momcare_platform.core.users.passwords import send_reset_link


class GovernanceRefused(Exception):
    """The action is not allowed on this account; the message is safe to show."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


# ── Hospitals ────────────────────────────────────────────────────────────────


def decide_hospital(organization, action: str, *, by, note: str = "", request=None) -> OrganizationDecision:
    """Approve / reject / suspend / reactivate. Raises ``review.ReviewRefused``."""
    with transaction.atomic():
        decision = review.decide(organization, action, by=by, note=note)
        audit.record(
            actor=by,
            action=f"hospital.{action}",
            target_type=PlatformAuditLog.TARGET_ORGANIZATION,
            target_id=organization.pk,
            target_label=organization.name,
            organization=organization,
            note=decision.note,
            metadata={
                "from_status": decision.from_status,
                "to_status": decision.to_status,
                "decision_id": str(decision.pk),
                "email_status": decision.email_status,
            },
            request=request,
        )
    return decision


# ── Deactivation requests ────────────────────────────────────────────────────


class DeactivationDecisionRefused(Exception):
    def __init__(self, message: str, code: str = "already_decided"):
        super().__init__(message)
        self.code = code


def decide_deactivation_request(deactivation_request, approve: bool, *, by, note: str = "", request=None):
    """Approve (the hospital is deactivated in the same transaction) or dismiss.
    Only a pending request can be decided; a decision is never reversed here."""
    with transaction.atomic():
        locked = OrganizationDeactivationRequest.objects.select_for_update().get(pk=deactivation_request.pk)
        if locked.status != OrganizationDeactivationRequest.STATUS_PENDING:
            raise DeactivationDecisionRefused(f"This request was already {locked.get_status_display().lower()}.")
        cleaned = (note or "").strip()
        if approve:
            approve_deactivation_request(locked, by=by, note=cleaned)
        else:
            dismiss_deactivation_request(locked, by=by, note=cleaned)
        org = locked.organization
        audit.record(
            actor=by,
            action="deactivation_request.approve" if approve else "deactivation_request.dismiss",
            target_type=PlatformAuditLog.TARGET_DEACTIVATION_REQUEST,
            target_id=locked.pk,
            target_label=org.name,
            organization=org,
            note=cleaned,
            metadata={"organization_is_active": org.is_active},
            request=request,
        )
    return locked


# ── User governance ──────────────────────────────────────────────────────────


def _is_platform_account(user) -> bool:
    return bool(user.is_superuser or user.role_code == settings.ROLE_PLATFORM_ADMIN)


def _guard(target, by) -> None:
    """A platform admin cannot lock out itself or another platform admin from
    the API: one compromised admin account must not be able to take every other
    admin out with it. Those accounts are managed in Django admin / the shell."""
    if target.pk == getattr(by, "pk", None):
        raise GovernanceRefused("You cannot do this to your own account.", "own_account")
    if _is_platform_account(target):
        raise GovernanceRefused(
            "Platform admin accounts are not managed from the console. Use Django admin.",
            "protected_account",
        )


def _user_audit(by, target, action: str, *, note: str = "", metadata: dict | None = None, request=None):
    audit.record(
        actor=by,
        action=action,
        target_type=PlatformAuditLog.TARGET_USER,
        target_id=target.pk,
        target_label=target.email,
        organization=target.organization,
        note=note,
        metadata=metadata,
        request=request,
    )


def suspend_user(target, *, by, reason: str, request=None) -> int:
    """Turn the account off and sign it out everywhere. Returns sessions ended.

    ``is_active=False`` is checked on every authenticated request (simplejwt's
    user lookup) and at sign-in and refresh, so access ends at once; ending the
    sessions as well means a later reactivation does not revive old tokens."""
    _guard(target, by)
    cleaned = (reason or "").strip()
    if not cleaned:
        raise GovernanceRefused("Give a reason for suspending this account.", "reason_required")
    if not target.is_active:
        raise GovernanceRefused("This account is already suspended.", "already_suspended")
    with transaction.atomic():
        target.is_active = False
        target.save(update_fields=["is_active", "updated_at"])
        ended = auth_sessions.end_all(target, AuthSession.REVOKED_ACCOUNT_SUSPENDED)
        _user_audit(by, target, "user.suspend", note=cleaned, metadata={"sessions_ended": ended}, request=request)
    return ended


def reactivate_user(target, *, by, note: str = "", request=None) -> None:
    _guard(target, by)
    if target.is_active:
        raise GovernanceRefused("This account is not suspended.", "not_suspended")
    with transaction.atomic():
        target.is_active = True
        target.save(update_fields=["is_active", "updated_at"])
        _user_audit(by, target, "user.reactivate", note=(note or "").strip(), request=request)


def force_password_reset(target, *, by, note: str = "", request=None) -> dict:
    """Email the owner a reset link and sign them out everywhere. The password
    itself is untouched: whoever knows it can still sign in until the owner
    uses the link (suspend the account as well if that matters)."""
    _guard(target, by)
    if not target.is_active:
        raise GovernanceRefused("Reactivate this account before resetting its password.", "account_suspended")
    with transaction.atomic():
        ended = auth_sessions.end_all(target, AuthSession.REVOKED_BY_PLATFORM_ADMIN)
        outcome = send_reset_link(target)
        _user_audit(
            by,
            target,
            "user.force_password_reset",
            note=(note or "").strip(),
            metadata={"sessions_ended": ended, "email_status": str(outcome)},
            request=request,
        )
    return {"sessions_ended": ended, "email_sent": bool(outcome), "email_status": str(outcome)}


def revoke_user_sessions(target, *, by, note: str = "", request=None) -> int:
    _guard(target, by)
    with transaction.atomic():
        ended = auth_sessions.end_all(target, AuthSession.REVOKED_BY_PLATFORM_ADMIN)
        _user_audit(
            by,
            target,
            "user.revoke_sessions",
            note=(note or "").strip(),
            metadata={"sessions_ended": ended},
            request=request,
        )
    return ended
