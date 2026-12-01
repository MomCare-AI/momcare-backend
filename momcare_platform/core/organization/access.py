"""Is this hospital allowed in right now?

Checked at login (always was), and since Phase 1 also on every token refresh
and on every authenticated API request. Before, a suspended hospital's staff
kept working until their refresh token ran out (up to 7 days), because only
the login screen ever asked.

The status is cached for ``ORG_STATUS_CACHE_SECONDS`` so the per-request check
costs a cache read, not a query. Saving an ``Organization`` clears its entry
(``signals.py``), so a suspension made through Django admin or a service takes
effect on the very next request in that worker -- and within the cache window
in every other worker, the cache being shared (database cache in production).
"""

from __future__ import annotations

from django.conf import settings
from django.core.cache import cache

_KEY = "org-access:{}"


def _messages() -> dict[str, str]:
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    return {
        Organization.STATUS_PENDING: (
            "Your hospital's application is still under review. "
            "You'll be able to sign in once a platform admin approves it."
        ),
        Organization.STATUS_REJECTED: (
            "Your hospital's application was not approved. "
            f"Contact {settings.SUPPORT_EMAIL} if you believe this is a mistake."
        ),
        Organization.STATUS_SUSPENDED: (
            f"Your hospital's access has been suspended. Please contact {settings.SUPPORT_EMAIL}."
        ),
    }


def _error_for(status: str | None, is_active: bool) -> dict | None:
    if status is None:
        return {"detail": "Your hospital's account could not be found.", "org_status": None}
    messages = _messages()
    if status in messages:
        return {"detail": messages[status], "org_status": status}
    if not is_active:
        return {"detail": "Your hospital's account is inactive.", "org_status": status}
    return None


def access_error_for_organization(organization) -> dict | None:
    """The refusal payload for an Organization instance, or None when allowed."""
    return _error_for(organization.status, organization.is_active)


def access_error_for_organization_id(organization_id) -> dict | None:
    """Same, by id, through the short-lived cache. Reads the row under whatever
    RLS context the caller has set (the hospital's own row is always visible to
    its own context)."""
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    key = _KEY.format(organization_id)
    cached = cache.get(key)
    if cached is None:
        row = Organization.objects.filter(pk=organization_id).values("status", "is_active").first()
        cached = (row["status"], row["is_active"]) if row else (None, False)
        cache.set(key, cached, settings.ORG_STATUS_CACHE_SECONDS)
    status, is_active = cached
    return _error_for(status, is_active)


def forget(organization_id) -> None:
    cache.delete(_KEY.format(organization_id))
