"""Writing ``AuthEvent`` rows (Phase 16, design A6/X11) -- the only writer.

Called from the sign-in, refresh, two-factor, sign-out and password views.
Best-effort like the audit log: a failure here is logged and swallowed, never
turned into a failed sign-in. Runs under ``bypass_rls()`` (the table's policy
admits nothing else) in a savepoint, so a database error cannot poison the
request's own transaction.

Nothing personal is stored beyond the account id: the email address only as a
keyed hash, the network only as a prefix.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.throttling import BaseThrottle

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.users.models import AuthEvent
from momcare_platform.core.users.portals import portal_or_none

logger = logging.getLogger(__name__)

RETENTION_DAYS = 90


def email_hash(email: str | None) -> str:
    """HMAC-SHA256 of the lowercased address, keyed with ``SECRET_KEY`` -- one
    address always gives the same value, and the value gives no address."""
    value = (email or "").strip().lower()
    if not value:
        return ""
    return hmac.new(settings.SECRET_KEY.encode(), value.encode(), hashlib.sha256).hexdigest()


def ip_prefix(request) -> str:
    """The client's network, never the address: IPv4 /24, IPv6 /48. The
    address is the one DRF trusts after ``NUM_PROXIES`` (the throttles' own);
    anything unreadable is left blank."""
    if request is None:
        return ""
    try:
        raw = BaseThrottle().get_ident(request)
        address = ipaddress.ip_address(str(raw).strip())
    except ValueError, TypeError, AttributeError:
        return ""
    prefix = 24 if address.version == 4 else 48
    return str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))


def _client_type(request) -> str:
    if request is None:
        return ""
    from momcare_platform.core.users.sessions import client_type_for  # noqa: PLC0415

    try:
        return client_type_for(request)
    except Exception:  # noqa: BLE001
        return ""


def record(kind: str, *, request=None, user=None, email: str | None = None, reason: str = "") -> None:
    """One event. ``user`` when the account is known; ``email`` (hashed here)
    when only the address typed is; both when both are."""
    try:
        role = getattr(getattr(user, "role", None), "code", None) or ""
        row = AuthEvent(
            kind=kind,
            user=user if getattr(user, "pk", None) else None,
            email_hash=email_hash(email if email is not None else getattr(user, "email", None)),
            role=role[:50],
            portal=(portal_or_none(user) or "") if user is not None else "",
            client_type=_client_type(request),
            ip_prefix=ip_prefix(request),
            reason=(reason or "")[:40],
        )
        with bypass_rls():
            row.save()
    except Exception:  # noqa: BLE001 - recording must never break signing in
        logger.warning("Could not record an auth event (%s)", kind, exc_info=True)


def prune(*, days: int = RETENTION_DAYS, dry_run: bool = False, now=None) -> int:
    """Delete events older than ``days``. Returns how many (would be) deleted."""
    cutoff = (now or timezone.now()) - timedelta(days=days)
    with bypass_rls():
        old = AuthEvent.objects.filter(created_at__lt=cutoff)
        count = old.count()
        if not dry_run and count:
            old.delete()
    return count
