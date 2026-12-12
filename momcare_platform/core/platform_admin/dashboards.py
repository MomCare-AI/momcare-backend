"""The AI cost and usage dashboard (design A3) and the security centre's
overview (design A6), Phase 23. Read from what Phase 16 started recording
(``AIUsageEvent``, ``AuthEvent``) and from sessions and two-factor devices.

Both are **aggregates computed by the database** in a fixed number of queries
whatever the volume (tested), and both are free of anything personal by
construction:

- AI usage holds no prompt and no answer (never stored); the cost is the
  provider's **reported** figure, summed only where reported -- calls without
  one are counted beside it, never estimated;
- the security centre never shows an email address or an email hash: accounts
  are named by id, display name, role and hospital (what the Users screen links
  to), unknown addresses only as counts, networks only as the stored prefix.

Callers run inside ``bypass_rls()`` (the console): every query here filters by
time explicitly, and nothing reads a clinical table.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from django.conf import settings
from django.db.models import Aggregate, Count, F, FloatField, Q, QuerySet, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.dateparse import parse_date

MAX_DAYS = 366
DEFAULT_DAYS = 30


class Percentile(Aggregate):
    """``percentile_cont(p) WITHIN GROUP (ORDER BY expr)``; NULL over no rows.
    (The reports module has the same helper; core may not import modules.)"""

    function = "percentile_cont"
    template = "%(function)s(%(percentile)s) WITHIN GROUP (ORDER BY %(expressions)s)"
    output_field = FloatField()

    def __init__(self, expression, percentile: float, **extra):
        super().__init__(expression, percentile=repr(float(percentile)), **extra)


class DashboardError(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class Window:
    start: date
    end: date

    @property
    def since(self) -> datetime:
        return datetime.combine(self.start, datetime.min.time(), tzinfo=UTC)

    @property
    def until(self) -> datetime:
        return datetime.combine(self.end + timedelta(days=1), datetime.min.time(), tzinfo=UTC)

    def as_dict(self) -> dict:
        return {"from": self.start, "to": self.end, "day_boundary": "UTC"}


def resolve_window(raw_from: str | None, raw_to: str | None, *, today: date | None = None) -> Window:
    """``from``/``to`` as dates (UTC days, inclusive); default the last 30 days;
    at most 366 days; not in the future."""
    today = today or timezone.now().astimezone(UTC).date()

    def parse(value, field):
        if not value:
            return None
        try:
            day = parse_date(str(value))
        except ValueError:
            day = None
        if day is None:
            raise DashboardError(field, "Use a date as YYYY-MM-DD.")
        if not 1900 <= day.year <= 2100:  # to=0001-01-10 overflowed the default window (500)
            raise DashboardError(field, "Use a date between 1900 and 2100.")
        return day

    end = parse(raw_to, "to") or today
    start = parse(raw_from, "from") or (end - timedelta(days=DEFAULT_DAYS - 1))
    if end > today:
        raise DashboardError("to", "The period cannot end in the future.")
    if start > end:
        raise DashboardError("from", "The period cannot start after it ends.")
    if (end - start).days + 1 > MAX_DAYS:
        raise DashboardError("from", f"At most {MAX_DAYS} days at a time.")
    return Window(start, end)


# ── AI cost and usage (A3) ───────────────────────────────────────────────────

AI_GROUPS = {
    "day": "day",
    "organization": "organization_id",
    "feature": "feature",
    "model": "model",
}


def _ai_figures(row: dict) -> dict:
    cost = row.get("reported_cost")
    return {
        "calls": row["calls"],
        "failures": row["failures"],
        "prompt_tokens": row["prompt_tokens"] or 0,
        "completion_tokens": row["completion_tokens"] or 0,
        "total_tokens": row["total_tokens"] or 0,
        # The provider's own figure, summed where it reported one; null when no
        # call in the group reported a cost (never 0, never an estimate).
        "cost_usd": str(cost) if cost is not None else None,
        "calls_with_cost": row["calls_with_cost"],
        "calls_without_cost": row["calls"] - row["calls_with_cost"],
        "latency_ms_p50": round(row["p50"]) if row.get("p50") is not None else None,
        "latency_ms_p90": round(row["p90"]) if row.get("p90") is not None else None,
    }


_AI_AGGREGATES = {
    "calls": Count("pk"),
    "failures": Count("pk", filter=Q(ok=False)),
    "prompt_tokens": Sum("prompt_tokens"),
    "completion_tokens": Sum("completion_tokens"),
    "total_tokens": Sum("total_tokens"),
    # Not named "cost": the filter below must read the column, not this sum.
    "reported_cost": Sum("cost"),
    "calls_with_cost": Count("pk", filter=Q(cost__isnull=False)),
    "p50": Percentile("latency_ms", 0.5),
    "p90": Percentile("latency_ms", 0.9),
}


def ai_usage(
    window: Window, *, organization_id=None, feature: str = "", model: str = "", group_by: str = "day"
) -> dict:
    """Totals and one row per group. Three queries (totals, groups, the
    hospital names when grouped by hospital)."""
    from momcare_platform.core.ai.models import AIUsageEvent  # noqa: PLC0415
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    if group_by not in AI_GROUPS:
        raise DashboardError("group_by", f"One of: {', '.join(AI_GROUPS)}.")
    events = AIUsageEvent.objects.filter(created_at__gte=window.since, created_at__lt=window.until)
    if organization_id == "platform":
        events = events.filter(organization__isnull=True)
    elif organization_id is not None:
        events = events.filter(organization_id=organization_id)
    if feature:
        events = events.filter(feature=feature)
    if model:
        events = events.filter(model=model)

    totals = _ai_figures(events.aggregate(**_AI_AGGREGATES))
    grouped: QuerySet = events.annotate(day=TruncDate("created_at", tzinfo=UTC)) if group_by == "day" else events
    column = AI_GROUPS[group_by]
    rows = list(grouped.values(column).annotate(**_AI_AGGREGATES).order_by(column))
    names = {}
    if group_by == "organization":
        ids = [row[column] for row in rows if row[column] is not None]
        names = dict(Organization.objects.filter(pk__in=ids).values_list("pk", "name"))
    feature_labels = dict(AIUsageEvent.FEATURE_CHOICES)
    groups = []
    for row in rows:
        key = row[column]
        if group_by == "organization":
            label = names.get(key, "Unknown hospital") if key is not None else "Platform-side (no hospital)"
            key = str(key) if key is not None else None
        elif group_by == "feature":
            label = feature_labels.get(key, key)
        elif group_by == "day":
            label = key.isoformat()
            key = key.isoformat()
        else:
            label = key
        groups.append({"key": key, "label": label, **_ai_figures(row)})
    return {
        "period": window.as_dict(),
        "filters": {
            "organization": str(organization_id) if organization_id else None,
            "feature": feature or None,
            "model": model or None,
        },
        "group_by": group_by,
        "totals": totals,
        "groups": groups,
        "cost_currency": "USD",
        "notes": [
            "Cost is what the AI provider reported for each call (OpenRouter usage accounting), summed only where it "
            "was reported; calls_without_cost says how many reported none. Nothing is estimated.",
            "Every attempt is a row (a retry is billed by the provider), so calls can exceed the features' requests.",
            "No prompt and no answer is ever stored; these are counts only.",
        ],
    }


# ── The security centre (A6) ─────────────────────────────────────────────────

WATCHED_KINDS = ("login_failed", "login_locked_out", "mfa_failed", "refresh_replay", "ip_refused")
TOP_TARGETED = 10
MFA_ROLES = ("platform_admin", "hospital_admin", "ngo_admin")


def security_overview(*, request=None, today: date | None = None) -> dict:
    """The console's security page: a fixed number of queries."""
    from momcare_platform.core.platform_admin import ip_rules  # noqa: PLC0415
    from momcare_platform.core.users.models import AuthEvent, AuthSession, TOTPDevice, User  # noqa: PLC0415
    from momcare_platform.core.users.portals import PORTAL_BY_ROLE  # noqa: PLC0415

    now = timezone.now()
    today = today or now.astimezone(UTC).date()
    window = Window(today - timedelta(days=DEFAULT_DAYS - 1), today)
    events = AuthEvent.objects.filter(created_at__gte=window.since, created_at__lt=window.until)

    by_day_kind = {
        (row["day"], row["kind"]): row["n"]
        for row in events.filter(kind__in=WATCHED_KINDS)
        .annotate(day=TruncDate("created_at", tzinfo=UTC))
        .values("day", "kind")
        .annotate(n=Count("pk"))
        .order_by()
    }
    per_day = []
    for offset in range(DEFAULT_DAYS):
        day = window.start + timedelta(days=offset)
        per_day.append({"day": day, **{kind: by_day_kind.get((day, kind), 0) for kind in WATCHED_KINDS}})
    totals = {kind: sum(row[kind] for row in per_day) for kind in WATCHED_KINDS}
    totals["login_succeeded"] = events.filter(kind="login_succeeded").count()

    targeted = [
        {
            "user_id": str(row["user_id"]),
            "name": f"{row['user__first_name']} {row['user__last_name']}".strip(),
            "role": row["user__role__code"],
            "organization_name": row["user__organization__name"],
            "ngo_name": row["user__ngo__name"],
            "is_active": row["user__is_active"],
            "failed_sign_ins": row["n"],
            "last_failed_at": row["last"],
        }
        for row in events.filter(kind__in=("login_failed", "login_locked_out", "mfa_failed"), user__isnull=False)
        .values(
            "user_id",
            "user__first_name",
            "user__last_name",
            "user__role__code",
            "user__organization__name",
            "user__ngo__name",
            "user__is_active",
        )
        .annotate(n=Count("pk"), last=_max("created_at"))
        .order_by("-n", "-last")[:TOP_TARGETED]
    ]
    unknown = events.filter(kind="login_failed", user__isnull=True).aggregate(
        events=Count("pk"), distinct_addresses=Count("email_hash", distinct=True)
    )

    sessions = (
        AuthSession.objects.filter(revoked_at__isnull=True, expires_at__gt=now)
        .values("client_type", role=F("user__role__code"))
        .annotate(n=Count("pk"))
        .order_by()
    )
    active_sessions: dict = {}
    for row in sessions:
        portal = PORTAL_BY_ROLE.get(row["role"] or "", "unknown")
        bucket = active_sessions.setdefault(portal, {"web": 0, "mobile": 0, "total": 0})
        bucket[row["client_type"]] = bucket.get(row["client_type"], 0) + row["n"]
        bucket["total"] += row["n"]

    accounts = dict(
        User.objects.filter(is_active=True, role__code__in=MFA_ROLES)
        .values_list("role__code")
        .annotate(n=Count("pk"))
        .order_by()
    )
    enrolled = dict(
        TOTPDevice.objects.filter(confirmed_at__isnull=False, user__is_active=True, user__role__code__in=MFA_ROLES)
        .values_list("user__role__code")
        .annotate(n=Count("pk"))
        .order_by()
    )
    from momcare_platform.core.users import mfa  # noqa: PLC0415

    mfa_rollout = [
        {
            "role": role,
            "active_accounts": accounts.get(role, 0),
            "enrolled": enrolled.get(role, 0),
            "enrolment_open": role in mfa.ENROLMENT_ROLES,
        }
        for role in MFA_ROLES
    ]
    return {
        "generated_at": now,
        "period": window.as_dict(),
        "failed_sign_ins_per_day": per_day,
        "totals": totals,
        "most_targeted_accounts": targeted,
        "unknown_address_attempts": unknown,
        "active_sessions": active_sessions,
        "mfa": {
            "platform_admin_mfa_required": settings.MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED,
            "by_role": mfa_rollout,
        },
        "ip_allowlist": ip_rules.status_for(request),
        "notes": [
            "Accounts are shown by id, name, role and tenant; an address that matches no account only as a count.",
            "Networks are stored as a prefix (IPv4 /24, IPv6 /48), never a full address.",
        ],
    }


def _max(field: str):
    from django.db.models import Max  # noqa: PLC0415

    return Max(field)
