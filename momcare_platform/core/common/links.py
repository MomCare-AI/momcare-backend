"""Links that open the patient app (Phase 4).

Built from ``settings.MOMCARE_MOBILE_APP_LINK_BASE`` -- never from the request,
for the same reason ``FRONTEND_URL`` is a setting: a Host header an attacker
controls must never end up inside an email.
"""

from __future__ import annotations

from urllib.parse import urlencode

from django.conf import settings


def mobile_app_link(path: str, **params: str) -> str | None:
    """``momcare://reset-password?uid=..&token=..`` (or the universal-link
    equivalent), or None when app links are switched off (empty setting)."""
    base = (settings.MOMCARE_MOBILE_APP_LINK_BASE or "").strip()
    if not base:
        return None
    # "momcare://" + "reset-password" reads as a scheme with a host; an https
    # base gets a separating slash like any URL path.
    link = base + path.lstrip("/") if base.endswith("://") else f"{base.rstrip('/')}/{path.lstrip('/')}"
    return f"{link}?{urlencode(params)}" if params else link
