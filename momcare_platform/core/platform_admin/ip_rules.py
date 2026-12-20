"""The platform admin's IP allow-list (Phase 23, design A6).

**Enforced only while at least one rule is active**, and never while the
break-glass variable ``DJANGO_MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_DISABLED`` is
true. When enforced, an address outside every active rule is refused at three
doors, each answering 403 ``ip_not_allowed`` and writing an ``AuthEvent``
``ip_refused``:

1. a platform admin's **sign-in** (password step and two-factor step), before
   any token exists (``users/api/auth.py``);
2. every **console request** (``IsPlatformAdmin``), so a token taken elsewhere
   is useless from outside;
3. every request under **``/admin/``** (``PlatformAdminIpMiddleware``), signed
   in or not -- Django admin is platform staff only.

The address is the one DRF trusts after ``NUM_PROXIES`` (the throttles' and
the sign-in events' own reading); one that cannot be read is outside every
rule (fail closed while enforced).

**Safe rollout** (the live admin must never be locked out by accident): the
table starts empty (no enforcement); a change that would leave the caller's
own address outside the active rules needs ``confirm_lockout: true``
(``would_lock_out``); the console says where the caller stands
(``status_for``); and the break-glass variable is a Railway change that needs
no database access.
"""

from __future__ import annotations

import ipaddress
import logging

from django.conf import settings
from django.core.cache import cache
from rest_framework.throttling import BaseThrottle

from momcare_platform.core.common.rls import bypass_rls

logger = logging.getLogger(__name__)

IP_NOT_ALLOWED = {
    "detail": "The platform console cannot be used from this network.",
    "code": "ip_not_allowed",
}
_CACHE_KEY = "platform-admin-ip-rules"
_CACHE_SECONDS = 30
MAX_RULES = 50

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def parse_cidr(value: str) -> Network:
    """A network in CIDR notation (a bare address is a /32 or /128). Host bits
    must be zero (``10.0.0.5/24`` is refused, so a rule means what it says)."""
    return ipaddress.ip_network(str(value).strip(), strict=True)


def client_address(request) -> Address | None:
    try:
        raw = BaseThrottle().get_ident(request)
        return ipaddress.ip_address(str(raw).strip())
    except ValueError, TypeError, AttributeError:
        return None


def break_glass() -> bool:
    return bool(getattr(settings, "MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_DISABLED", False))


def active_networks() -> list[Network]:
    cached = cache.get(_CACHE_KEY)
    if cached is not None:
        return [ipaddress.ip_network(cidr) for cidr in cached]
    from momcare_platform.core.platform_admin.models import PlatformAdminIpRule  # noqa: PLC0415

    with bypass_rls():
        cidrs = list(PlatformAdminIpRule.objects.filter(is_active=True).values_list("cidr", flat=True))
    networks = []
    for cidr in cidrs:
        try:
            networks.append(ipaddress.ip_network(cidr))
        except ValueError:
            # Never stored (the API validates), but a bad row must not open the door.
            # Review batch 62: skipping it alone did -- the only active rule
            # unreadable left no network, and no network means "not enforced".
            # It stands for a network nobody signs in from, so enforcement stays on.
            logger.error("An unreadable admin IP rule; enforcement stays on")
            networks.append(UNREADABLE_RULE)
    cache.set(_CACHE_KEY, [str(n) for n in networks], _CACHE_SECONDS)
    return networks


# Matches no client address (0.0.0.0 is never a peer): stands in for a rule that
# cannot be read, so the allow-list stays enforced (fail closed).
UNREADABLE_RULE = ipaddress.ip_network("0.0.0.0/32")


def clear_cache() -> None:
    cache.delete(_CACHE_KEY)


def enforced() -> bool:
    return not break_glass() and bool(active_networks())


def address_allowed(address: Address | None, networks: list[Network]) -> bool:
    if not networks:
        return True
    if address is None:
        return False
    return any(address.version == network.version and address in network for network in networks)


def allows(request) -> bool:
    if break_glass():
        return True
    return address_allowed(client_address(request), active_networks())


def record_refusal(request, user=None, *, where: str) -> None:
    from momcare_platform.core.users import auth_events  # noqa: PLC0415
    from momcare_platform.core.users.models import AuthEvent  # noqa: PLC0415

    auth_events.record(AuthEvent.KIND_IP_REFUSED, request=request, user=user, reason=where)


def defer_refusal(request, user, *, where: str) -> None:
    """For a refusal raised as an exception (a DRF permission): DRF rolls the
    request's transaction back on it, which would take the event with it, so
    the event is written by ``PlatformAdminIpMiddleware`` once the response is
    on its way out (outside that transaction)."""
    raw = getattr(request, "_request", request)
    raw.momcare_ip_refusal = {"user": user if is_platform_account(user) else None, "where": where}


def is_platform_account(user) -> bool:
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    role = getattr(getattr(user, "role", None), "code", None)
    return bool(user.is_superuser or role == settings.ROLE_PLATFORM_ADMIN)


def would_lock_out(request, networks_after: list[Network]) -> bool:
    """Would the caller's own address be outside ``networks_after`` (the active
    rules once a change is made)? Always false under break-glass or with no
    active rule left."""
    if break_glass() or not networks_after:
        return False
    return not address_allowed(client_address(request), networks_after)


def status_for(request) -> dict:
    networks = active_networks()
    address = client_address(request) if request is not None else None
    return {
        "enforced": not break_glass() and bool(networks),
        "active_rules": len(networks),
        "break_glass": break_glass(),
        # The caller's own address (their own, shown to them so they can add it).
        "your_address": str(address) if address is not None else None,
        "you_are_allowed": True if break_glass() else address_allowed(address, networks),
    }


class PlatformAdminIpMiddleware:
    """Door 3: ``/admin/`` from outside the allow-list is refused while it is
    enforced, whoever asks (the login page included). Also writes the event of
    a console refusal (door 2) after the view's transaction has ended."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        admin_url = settings.ADMIN_URL
        prefix = admin_url if admin_url.startswith("/") else f"/{admin_url}"
        if request.path.startswith(prefix) and not allows(request):
            from django.http import HttpResponseForbidden  # noqa: PLC0415

            user = getattr(request, "user", None)
            record_refusal(request, user if is_platform_account(user) else None, where="admin_site")
            return HttpResponseForbidden("The admin site cannot be used from this network (ip_not_allowed).")
        response = self.get_response(request)
        refusal = getattr(request, "momcare_ip_refusal", None)
        if refusal is not None:
            record_refusal(request, refusal["user"], where=refusal["where"])
        return response
