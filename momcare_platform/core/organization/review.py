"""The rules for a platform admin's decision on a hospital (Phase 9).

One place, called by both the platform-admin API and Django admin, so the two
paths cannot drift (the frontend contract's decision D3). The tables mirror the
ones the frontend already encodes and tests in ``platformAdminRepository.ts``:

    pending   -> approve -> approved
    pending   -> reject  -> rejected
    approved  -> suspend -> suspended
    suspended -> reactivate -> approved
    rejected  -> (nothing: the applicant must apply again)

Everything else is refused. ``reject`` and ``suspend`` need a written reason.

Why a rejected application is final here: the roadmap said "rejected ->
approved only by an explicit re-review", the frontend's rules say a rejected
applicant re-applies (its decision D5), and the frontend's rules are what the
review screen enforces. Following the frontend keeps one rule on both sides;
a mistaken rejection is undone by the hospital registering again (a fresh
application with fresh evidence), which is also the honest record.
"""

from __future__ import annotations

from django.db import transaction

from momcare_platform.core.organization.models import Organization, OrganizationDecision

APPROVE = OrganizationDecision.ACTION_APPROVE
REJECT = OrganizationDecision.ACTION_REJECT
SUSPEND = OrganizationDecision.ACTION_SUSPEND
REACTIVATE = OrganizationDecision.ACTION_REACTIVATE
ACTIONS = (APPROVE, REJECT, SUSPEND, REACTIVATE)

TRANSITIONS: dict[str, dict[str, str]] = {
    Organization.STATUS_PENDING: {APPROVE: Organization.STATUS_APPROVED, REJECT: Organization.STATUS_REJECTED},
    Organization.STATUS_APPROVED: {SUSPEND: Organization.STATUS_SUSPENDED},
    Organization.STATUS_SUSPENDED: {REACTIVATE: Organization.STATUS_APPROVED},
    Organization.STATUS_REJECTED: {},
}

REASON_REQUIRED = frozenset({REJECT, SUSPEND})

# Longest reason accepted; a review note is a few sentences, not a document.
NOTE_MAX_LENGTH = 2000

_PAST = {APPROVE: "approved", REJECT: "rejected", SUSPEND: "suspended", REACTIVATE: "reactivated"}


class ReviewRefused(Exception):
    """The decision is not allowed; the message is safe to show the reviewer."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


def available_actions(status: str) -> list[str]:
    return list(TRANSITIONS.get(status, {}))


def action_for(from_status: str, to_status: str) -> str | None:
    """The action that moves ``from_status`` to ``to_status``, if one is allowed."""
    for action, target in TRANSITIONS.get(from_status, {}).items():
        if target == to_status:
            return action
    return None


def check(organization: Organization, action: str, note: str = "") -> tuple[str, str]:
    """Validate a decision without making it. Returns ``(target_status, note)``."""
    if action not in ACTIONS:
        raise ReviewRefused(f"Unknown action: {action}.", "invalid_action")
    target = TRANSITIONS.get(organization.status, {}).get(action)
    if target is None:
        label = organization.get_status_display().lower()
        raise ReviewRefused(f"A hospital that is {label} cannot be {_PAST[action]}.", "invalid_transition")
    cleaned = (note or "").strip()
    if action in REASON_REQUIRED and not cleaned:
        raise ReviewRefused("Give a reason for this decision.", "reason_required")
    if len(cleaned) > NOTE_MAX_LENGTH:
        raise ReviewRefused(f"Keep the note under {NOTE_MAX_LENGTH} characters.", "note_too_long")
    return target, cleaned


def decide(organization: Organization, action: str, *, by, note: str = "") -> OrganizationDecision:
    """Make a decision: rules first, then ``set_review_status`` (which writes
    the review stamp, the default Location, the one email and the history row).

    The row is locked for the decision, so two reviewers pressing different
    buttons at once cannot both act on the same starting status."""
    with transaction.atomic():
        locked = Organization.objects.select_for_update().get(pk=organization.pk)
        target, cleaned = check(locked, action, note)
        decision = locked.set_review_status(target, by=by, note=cleaned, action=action)
    # Every allowed transition changes the status, so a decision row exists.
    assert decision is not None  # noqa: S101 - an invariant of TRANSITIONS, not input validation
    organization.refresh_from_db()
    return decision
