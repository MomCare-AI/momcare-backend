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
from django.db import connection, transaction

from momcare_platform.core.organization import review
from momcare_platform.core.organization.models import OrganizationDeactivationRequest, OrganizationDecision
from momcare_platform.core.organization.services import approve_deactivation_request, dismiss_deactivation_request
from momcare_platform.core.platform_admin import audit
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users import auth_events
from momcare_platform.core.users import sessions as auth_sessions
from momcare_platform.core.users.models import AuthEvent, AuthSession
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


def suspended_by_platform(user) -> bool:
    """Whether the console's last word on this account is a suspension (review
    batch 57: an NGO admin's "reactivate member" undid it, and the console still
    read the account as suspended). Only the console lifts it."""
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

    with bypass_rls():
        last = (
            PlatformAuditLog.objects.filter(
                target_type=PlatformAuditLog.TARGET_USER,
                target_id=str(user.pk),
                action__in=("user.suspend", "user.reactivate"),
            )
            .order_by("-created_at", "-id")
            .values_list("action", flat=True)
            .first()
        )
    return last == "user.suspend"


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
        auth_events.record(AuthEvent.KIND_SESSION_REVOKED, request=request, user=target, reason="platform_admin")
        _user_audit(
            by,
            target,
            "user.revoke_sessions",
            note=(note or "").strip(),
            metadata={"sessions_ended": ended},
            request=request,
        )
    return ended


# ── Feature switches (Phase 16) ──────────────────────────────────────────────


class FeatureSwitchRefused(Exception):
    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


def set_feature(organization, key: str, *, enabled: bool, reason: str = "", by, request=None):
    """Switch one feature on or off for one hospital (design X6). A locked
    feature can never be switched off; switching off needs a reason (the
    hospital reads it). Audited. Returns the stored ``ModuleRegistry`` row."""
    from django.utils import timezone  # noqa: PLC0415

    from momcare_platform.core.organization import features  # noqa: PLC0415
    from momcare_platform.core.organization.models import ModuleRegistry  # noqa: PLC0415

    feature = features.get(key)  # UnknownFeature for a key not in the catalogue
    reason = (reason or "").strip()
    if feature.locked and not enabled:
        raise FeatureSwitchRefused(
            f"{feature.label} is a safety feature and can never be switched off.", "feature_locked"
        )
    if not enabled and not reason:
        raise FeatureSwitchRefused(
            "Say why the feature is being switched off; the hospital will see it.", "reason_required"
        )
    with transaction.atomic():
        row = ModuleRegistry.objects.select_for_update().filter(organization=organization, module_key=key).first()
        previous = row.is_active if row is not None else True
        if row is None:
            row = ModuleRegistry(organization=organization, module_key=key, display_name=feature.label)
        row.display_name = feature.label
        row.is_active = enabled
        row.reason = reason[:500]
        row.changed_by = by
        row.changed_at = timezone.now()
        if enabled and not previous:
            row.activated_on = row.changed_at
        row.save()
        audit.record(
            actor=by,
            action="hospital.feature_enabled" if enabled else "hospital.feature_disabled",
            target_type=PlatformAuditLog.TARGET_ORGANIZATION,
            target_id=organization.pk,
            target_label=organization.name,
            organization=organization,
            note=reason,
            metadata={"feature": key, "from": previous, "to": enabled},
            request=request,
        )
    return row


# ── Phase 23: the admin IP allow-list (design A6) ────────────────────────────


class IpRuleRefused(Exception):
    def __init__(self, message: str, code: str, status: int = 400, **extra):
        super().__init__(message)
        self.code = code
        self.status = status
        self.extra = extra


def _networks_after(*, change=None, new=None) -> list:
    """The active networks once ``change`` (rule, its new cidr, its new
    is_active) or ``new`` (cidr, is_active) is applied."""
    import ipaddress  # noqa: PLC0415

    from momcare_platform.core.platform_admin import ip_rules  # noqa: PLC0415
    from momcare_platform.core.platform_admin.models import PlatformAdminIpRule  # noqa: PLC0415

    networks = []
    for rule in PlatformAdminIpRule.objects.filter(is_active=True):
        if change is not None and rule.pk == change[0].pk:
            continue
        try:
            networks.append(ipaddress.ip_network(rule.cidr))
        except ValueError:
            # The same stand-in as enforcement (batch 62): an unreadable row no
            # longer makes every change to the list a 500.
            networks.append(ip_rules.UNREADABLE_RULE)
    if change is not None and change[2]:
        networks.append(change[1])
    if new is not None and new[1]:
        networks.append(new[0])
    return networks


# Advisory lock key serialising every change to the admin IP allow-list.
IP_RULES_LOCK_KEY = 230_100


def save_ip_rule(rule, *, data: dict, by, confirm_lockout: bool, request=None):
    """Create (``rule`` None) or change an admin IP rule. A change that would
    leave the caller's own address outside the active rules is refused unless
    ``confirm_lockout`` (design A6's safe rollout). Audited."""
    from momcare_platform.core.platform_admin import ip_rules  # noqa: PLC0415
    from momcare_platform.core.platform_admin.models import PlatformAdminIpRule  # noqa: PLC0415

    with transaction.atomic():
        # One change at a time, read fresh under the lock: two admins each
        # switching off the other's rule both passed the lock-out check (each
        # still saw the other's rule active) and shut everyone out; a stale
        # copy of the rule wrote another admin's new cidr back.
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [IP_RULES_LOCK_KEY])
        created = rule is None
        if not created:
            rule = PlatformAdminIpRule.objects.select_for_update().get(pk=rule.pk)
        if created and PlatformAdminIpRule.objects.count() >= ip_rules.MAX_RULES:
            raise IpRuleRefused(f"At most {ip_rules.MAX_RULES} rules.", "too_many_rules")
        network = data.get("network") or (ip_rules.parse_cidr(rule.cidr) if rule else None)
        active = data.get("is_active", rule.is_active if rule else True)
        after = _networks_after(new=(network, active)) if created else _networks_after(change=(rule, network, active))
        if ip_rules.would_lock_out(request, after) and not confirm_lockout:
            address = ip_rules.client_address(request)
            raise IpRuleRefused(
                "This would refuse the network you are using now, and sign you out of the console. Add a rule "
                "for your own network first, or send confirm_lockout: true if that is what you mean.",
                "confirm_lockout_required",
                status=409,
                your_address=str(address) if address is not None else None,
            )
        before = {} if created else {"cidr": rule.cidr, "label": rule.label, "is_active": rule.is_active}
        if created:
            rule = PlatformAdminIpRule(created_by=by)
        if network is not None:
            rule.cidr = str(network)
        if "label" in data:
            rule.label = data["label"]
        rule.is_active = active
        rule.updated_by = by
        rule.save()
        audit.record(
            actor=by,
            action="ip_rule.created" if created else "ip_rule.updated",
            target_type=PlatformAuditLog.TARGET_IP_RULE,
            target_id=rule.pk,
            target_label=f"{rule.cidr} ({rule.label})",
            metadata={
                "from": before,
                "to": {"cidr": rule.cidr, "label": rule.label, "is_active": rule.is_active},
                "confirmed_lockout": bool(confirm_lockout),
            },
            request=request,
        )
    # Now and again after the request's commit: cleared only before it, a
    # sign-in in between cached the old rules again for up to 30 seconds.
    ip_rules.clear_cache()
    transaction.on_commit(ip_rules.clear_cache)
    return rule


# ── Phase 23: retention periods (design A8) ──────────────────────────────────


class RetentionRefused(Exception):
    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


def set_retention(key: str, *, value: int | None, reason: str, by, request=None) -> None:
    """Override one operational period inside its bounds (``value``), or go back
    to the environment's value (``value`` None). Needs a reason. Audited."""
    from momcare_platform.core.common import retention  # noqa: PLC0415
    from momcare_platform.core.platform_admin.models import RetentionSetting  # noqa: PLC0415

    item = retention.get(key)
    if not item.editable:
        raise RetentionRefused(f"{item.label} is a fixed rule and cannot be changed here.", "retention_fixed")
    reason = (reason or "").strip()
    if not reason:
        raise RetentionRefused("Say why the period changes; it is kept in the audit log.", "reason_required")
    minimum, maximum = item.minimum or 0, item.maximum or 0
    if value is not None and not (minimum <= value <= maximum):
        raise RetentionRefused(
            f"{item.label}: between {item.minimum} and {item.maximum} {item.unit}.", "out_of_bounds"
        )
    with transaction.atomic():
        before = retention.effective(key)
        if value is None:
            RetentionSetting.objects.filter(key=key).delete()
        else:
            RetentionSetting.objects.update_or_create(
                key=key, defaults={"value": value, "reason": reason[:500], "updated_by": by}
            )
        audit.record(
            actor=by,
            action="retention.reset" if value is None else "retention.changed",
            target_type=PlatformAuditLog.TARGET_RETENTION,
            target_id=key,
            target_label=item.label,
            note=reason,
            metadata={"from": before, "to": retention.effective(key), "unit": item.unit},
            request=request,
        )


def set_hospital_access(organization, *, active: bool, by, reason: str = "", request=None) -> None:
    """Retire or restore a hospital's platform access (Django admin's bulk
    actions), audited like every other platform-admin action. Review batch 43:
    the actions called the organization services directly and wrote no
    ``PlatformAuditLog`` row, so access turned off or on from /admin/ never
    showed in the activity log or its export."""
    from momcare_platform.core.organization.services import (  # noqa: PLC0415
        deactivate_organization,
        reactivate_organization,
    )

    with transaction.atomic():
        if active:
            reactivate_organization(organization)
        else:
            deactivate_organization(organization, by=by, reason=reason)
        audit.record(
            actor=by,
            action="hospital.reactivate_access" if active else "hospital.deactivate_access",
            target_type=PlatformAuditLog.TARGET_ORGANIZATION,
            target_id=organization.pk,
            target_label=organization.name,
            organization=organization,
            note=reason,
            request=request,
        )
