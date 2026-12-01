"""Writing the platform admin's audit trail (``PlatformAuditLog``).

``record`` is the only writer. It runs under ``bypass_rls()`` itself, because
the table's policy admits nothing else, and callers reach it from several
contexts (console views, Django admin, the sign-in flow)."""

from __future__ import annotations

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.platform_admin.models import PlatformAuditLog


def client_ip(request) -> str | None:
    if request is None:
        return None
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    return request.META.get("REMOTE_ADDR") or None


def record(
    *,
    actor,
    action: str,
    target_type: str,
    target_id="",
    target_label: str = "",
    organization=None,
    note: str = "",
    metadata: dict | None = None,
    request=None,
) -> PlatformAuditLog:
    with bypass_rls():
        return PlatformAuditLog.objects.create(
            actor=actor if getattr(actor, "pk", None) else None,
            actor_email=getattr(actor, "email", "") or "",
            action=action,
            target_type=target_type,
            target_id=str(target_id or ""),
            target_label=(target_label or "")[:255],
            organization=organization,
            note=note or "",
            metadata=metadata or {},
            ip_address=client_ip(request),
        )
