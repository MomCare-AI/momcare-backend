"""MomCare Plus (26 Dec 2026, docs/design/2026-12-26-momcare-plus-design.md).

Every mother has a small free daily amount of the two features that cost money
to run (the AI assistant and the meal photo scan); MomCare Plus raises both. A
platform admin gives Plus to a hospital (all its patients) or to one mother.
**No payment is taken**: no gateway is connected (``payments.py``), and the API
says so (``payments_available``).

**Never a limit on safety** (design X14 holds): readings, risk, alerts, SOS,
danger signs, appointments, medicines, messages and lab reports never read this
module, and a question with a danger sign or self-harm words is answered whatever
is left of her day.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.settings import api_settings

from momcare_platform.core.billing import payments
from momcare_platform.core.billing.models import PlusGrant
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.platform_admin import audit
from momcare_platform.core.platform_admin.models import PlatformAuditLog

FREE = "free"
PLUS = "plus"
SOURCE_HOSPITAL = "hospital"
SOURCE_PERSONAL = "personal"

FEATURE_ASSISTANT = "assistant"
FEATURE_MEAL_SCAN = "meal_scan"
LIMIT_REACHED = "daily_limit_reached"


@dataclass(frozen=True)
class PlusStatus:
    active: bool = False
    source: str | None = None
    ends_on: date | None = None

    @property
    def plan(self) -> str:
        return PLUS if self.active else FREE


@dataclass(frozen=True)
class Allowance:
    """One feature's day (a rolling 24 hours): how much she has used, and when
    the next one is free again (None while some are left)."""

    limit: int
    used: int
    resets_at: datetime | None = None

    @property
    def left(self) -> int:
        return max(0, self.limit - self.used)

    def payload(self) -> dict:
        return {
            "limit": self.limit,
            "used": min(self.used, self.limit),
            "left": self.left,
            "resets_at": self.resets_at if self.left == 0 else None,
        }


def _open_grants(on: date):
    return PlusGrant.objects.filter(ended_at__isnull=True).filter(Q(ends_on__isnull=True) | Q(ends_on__gte=on))


def plus_for(user) -> PlusStatus:
    """Whether she has Plus now: her own grant or her hospital's. ``ends_on`` is
    her last day of it. The table is platform-only, so it is read under the
    bypass with an explicit filter on her and her hospital."""
    whose = Q(user_id=user.pk)
    if user.organization_id is not None:
        whose |= Q(organization_id=user.organization_id)
    with bypass_rls():
        grants = list(_open_grants(timezone.now().date()).filter(whose))
    if not grants:
        return PlusStatus()
    best = max(grants, key=lambda grant: grant.ends_on or date.max)
    source = SOURCE_PERSONAL if best.user_id else SOURCE_HOSPITAL
    return PlusStatus(active=True, source=source, ends_on=best.ends_on)


def daily_limit(feature: str, plan: str) -> int:
    if feature == FEATURE_MEAL_SCAN:
        return settings.MOMCARE_MEAL_SCANS_PLUS if plan == PLUS else settings.MOMCARE_MEAL_SCANS_FREE
    return int(api_settings.DEFAULT_THROTTLE_RATES[assistant_scope(plan)].split("/")[0])


def assistant_scope(plan: str) -> str:
    return "assistant_plus" if plan == PLUS else "assistant"


def plan_limits(plan: str) -> dict:
    return {feature: daily_limit(feature, plan) for feature in (FEATURE_ASSISTANT, FEATURE_MEAL_SCAN)}


def payments_available() -> bool:
    return payments.provider().takes_payments


REFUSALS = {
    FEATURE_ASSISTANT: "You have used today's questions. Danger signs and SOS always work.",
    FEATURE_MEAL_SCAN: "You have used today's meal scans. You can still type what you ate.",
}


def refusal(feature: str, allowance: Allowance, status: PlusStatus) -> dict:
    """The 429 body once her day's amount is used."""
    return {
        "detail": REFUSALS[feature],
        "code": LIMIT_REACHED,
        "feature": feature,
        "plan": status.plan,
        "limit": allowance.limit,
        "plus_limit": daily_limit(feature, PLUS),
        "resets_at": allowance.resets_at,
    }


def retry_after(allowance: Allowance) -> str:
    seconds = (allowance.resets_at - timezone.now()).total_seconds() if allowance.resets_at else 0
    return str(max(1, math.ceil(seconds)))


# ── The console ──────────────────────────────────────────────────────────────


def _target(organization, user) -> dict:
    if user is not None:
        return {
            "target_type": PlatformAuditLog.TARGET_USER,
            "target_id": user.pk,
            "target_label": f"{user.first_name} {user.last_name}".strip() or str(user.pk),
            "organization": user.organization,
        }
    return {
        "target_type": PlatformAuditLog.TARGET_ORGANIZATION,
        "target_id": organization.pk,
        "target_label": organization.name,
        "organization": organization,
    }


def current_grant(*, organization=None, user=None) -> PlusGrant | None:
    """The grant not ended by hand (it may have run past its last day)."""
    return PlusGrant.objects.filter(organization=organization, user=user, ended_at__isnull=True).first()


@transaction.atomic
def give(*, organization=None, user=None, ends_on: date | None, note: str, by, request=None) -> PlusGrant:
    """Give Plus to a hospital or to one mother, or change its last day."""
    grant = (
        PlusGrant.objects.select_for_update()
        .filter(organization=organization, user=user, ended_at__isnull=True)
        .first()
    )
    created = grant is None
    grant = grant or PlusGrant(organization=organization, user=user, granted_by=by)
    before = grant.ends_on
    grant.ends_on = ends_on
    grant.note = note
    grant.changed_by = by
    grant.save()
    metadata = {"ends_on": ends_on.isoformat() if ends_on else None}
    if not created:
        metadata["from"] = before.isoformat() if before else None
    audit.record(
        actor=by,
        action="plus.given" if created else "plus.updated",
        metadata=metadata,
        request=request,
        **_target(organization, user),
    )
    return grant


@transaction.atomic
def end(*, organization=None, user=None, by, request=None) -> bool:
    """End Plus now. False when there was none to end."""
    grant = (
        PlusGrant.objects.select_for_update()
        .filter(organization=organization, user=user, ended_at__isnull=True)
        .first()
    )
    if grant is None:
        return False
    grant.ended_at = timezone.now()
    grant.changed_by = by
    grant.save(update_fields=["ended_at", "changed_by", "updated_at"])
    audit.record(actor=by, action="plus.ended", request=request, **_target(organization, user))
    return True
