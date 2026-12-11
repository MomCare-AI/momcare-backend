"""Writing the platform admin's audit trail (``PlatformAuditLog``).

``record`` is the only writer. It runs under ``bypass_rls()`` itself, because
the table's policy admits nothing else, and callers reach it from several
contexts (console views, Django admin, the sign-in flow)."""

from __future__ import annotations

import ipaddress

from rest_framework.throttling import BaseThrottle

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.platform_admin.models import PlatformAuditLog


def client_ip(request) -> str | None:
    """The caller's address the way the throttles and the IP allow-list read
    it: X-Forwarded-For trusted only as far as ``NUM_PROXIES``. The first entry
    of that header is whatever the client wrote (a forged address in the audit
    trail, or ``junk`` that failed the insert with a 500)."""
    if request is None:
        return None
    try:
        return str(ipaddress.ip_address(str(BaseThrottle().get_ident(request)).strip()))
    except ValueError, TypeError, AttributeError:
        return None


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
