"""Is this NGO allowed in right now? (Phase 10A)

The NGO twin of ``organization/access.py``: checked at sign-in, on every token
refresh, and on every authenticated request of an NGO user. Only a verified NGO
signs in; pending / under review / rejected / suspended answer with the reason.
Cached for ``ORG_STATUS_CACHE_SECONDS``; saving an ``Ngo`` clears its entry
(``signals.py``), so a suspension bites on the members' very next request.
"""

from __future__ import annotations

from django.conf import settings
from django.core.cache import cache

_KEY = "ngo-access:{}"


def _messages() -> dict[str, str]:
    from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

    return {
        Ngo.STATUS_PENDING: "Your NGO's application is still under review. You can sign in once MomCare verifies it.",
        Ngo.STATUS_UNDER_REVIEW: (
            "Your NGO's application is being reviewed. You can sign in once MomCare verifies it."
        ),
        Ngo.STATUS_REJECTED: (
            f"Your NGO's application was not approved. Contact {settings.SUPPORT_EMAIL} if you believe this is a mistake."
        ),
        Ngo.STATUS_SUSPENDED: f"Your NGO's access has been suspended. Please contact {settings.SUPPORT_EMAIL}.",
    }


def _error_for(status: str | None) -> dict | None:
    if status is None:
        return {"detail": "Your NGO's account could not be found.", "ngo_status": None}
    messages = _messages()
    if status in messages:
        return {"detail": messages[status], "ngo_status": status}
    return None


def access_error_for_ngo(ngo) -> dict | None:
    return _error_for(ngo.status if ngo is not None else None)


def access_error_for_ngo_id(ngo_id) -> dict | None:
    """By id, through the cache. Reads the row under the caller's RLS context
    (an NGO's own row is always visible to its own context)."""
    from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

    key = _KEY.format(ngo_id)
    status = cache.get(key)
    if status is None:
        status = Ngo.objects.filter(pk=ngo_id).values_list("status", flat=True).first() or ""
        cache.set(key, status, settings.ORG_STATUS_CACHE_SECONDS)
    return _error_for(status or None)


def forget(ngo_id) -> None:
    cache.delete(_KEY.format(ngo_id))
