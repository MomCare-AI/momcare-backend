"""Feature switches, enforced (Phase 16, design X6).

One implementation for every switchable feature: ``FeatureGatedView`` on the
API views, ``feature_enabled`` / ``require_feature`` below the API (tasks,
sweeps, signal handlers). The catalogue and the "absent row = on" semantics
live in ``core/organization/features.py``.

Refusal is **403** ``feature_disabled``. It used to be 503 (``ModuleInactive``,
never used by anything): a 503 tells a client to retry, and a switched-off
feature will not come back by retrying.

The hospital is ``request.user.organization_id``: a staff member's hospital,
and, for her app, the hospital she is enrolled at (her account's
organization, set at enrolment). A caller with no hospital -- a platform
admin, a woman before enrolment, an NGO member -- has nothing to switch, so
the gate lets it through to the view's own permission and scoping rules.
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.exceptions import APIException

from momcare_platform.core.organization import features


class FeatureDisabled(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = "This feature is switched off for your hospital."
    default_code = "feature_disabled"

    def __init__(self, key: str):
        label = features.get(key).label
        super().__init__(
            detail={
                "detail": f"{label} is switched off for your hospital.",
                "code": "feature_disabled",
                "feature": key,
            }
        )


# Kept for any caller of the old name; the gate is no longer a 503.
ModuleInactive = FeatureDisabled


def feature_enabled(key: str, organization_id) -> bool:
    return features.is_enabled(key, organization_id)


def require_feature(key: str, organization_id) -> None:
    """Raise ``FeatureDisabled`` (403) when ``key`` is off for this hospital."""
    if not features.is_enabled(key, organization_id):
        raise FeatureDisabled(key)


class FeatureGatedView:
    """Mixin: 403 ``feature_disabled`` when ``feature_key`` is off for the
    caller's hospital. Put it first among the bases so its ``initial()`` runs
    (authentication and permissions still run before it, inside ``super()``).
    """

    feature_key: str = ""

    def initial(self, request, *args, **kwargs):
        # Real initial() comes from the DRF view this mixin is combined with.
        super().initial(request, *args, **kwargs)  # type: ignore[misc]
        if self.feature_key:
            require_feature(self.feature_key, getattr(request.user, "organization_id", None))
