"""The caller's address, read one way everywhere it is stored."""

from __future__ import annotations

import ipaddress

from rest_framework.throttling import BaseThrottle


def client_ip(request) -> str | None:
    """The caller's address the way the throttles and the IP allow-list read
    it: X-Forwarded-For trusted only as far as ``NUM_PROXIES``, and only a
    real address. The first entry of that header is whatever the client wrote
    -- a forged address in the audit trail, or ``junk`` that failed the
    ``inet`` insert (a PHI read's audit row lost, a document download 500)."""
    if request is None:
        return None
    try:
        return str(ipaddress.ip_address(str(BaseThrottle().get_ident(request)).strip()))
    except ValueError, TypeError, AttributeError:
        return None
