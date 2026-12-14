"""GET /api/app/config/: what the patient app reads on launch (Phase 4).

Public on purpose -- the app needs it before anyone signs in (to say "please
update"), and nothing in it is about a person or a hospital. Every value comes
from settings, so a forced update or a feature switch is an environment change
and a redeploy, not a code change.
"""

from __future__ import annotations

from typing import ClassVar

from django.conf import settings
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from momcare_platform.core.common.languages import SUPPORTED_LANGUAGES
from momcare_platform.core.patients import consents

MAX_VERSION_LENGTH = 64


def parse_version(value: str) -> tuple[int, ...] | None:
    """``"1.4.2"`` -> ``(1, 4, 2)``; anything else (``"1.4-beta"``, empty) -> None."""
    text = (value or "").strip()
    # A version is short: an X-App-Version of 4,301 digits reached int() and
    # answered 500 (Python refuses to convert that many digits).
    if len(text) > MAX_VERSION_LENGTH:
        return None
    parts = text.split(".")
    if not parts or not all(part.isascii() and part.isdigit() and len(part) <= 9 for part in parts):
        return None
    return tuple(int(part) for part in parts)


def _compare(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    width = max(len(a), len(b))
    a, b = a + (0,) * (width - len(a)), b + (0,) * (width - len(b))
    return (a > b) - (a < b)


class AppConfigView(APIView):
    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    permission_classes = [AllowAny]
    # The meta scope (per address, per minute), never the default anonymous
    # 100/day: every app launch asks, and a hospital's phones share an address.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "meta"

    def get(self, request):
        minimum = settings.MOMCARE_APP_MIN_SUPPORTED_VERSION
        latest = settings.MOMCARE_APP_LATEST_VERSION
        enabled = set(settings.MOMCARE_APP_FEATURES_ENABLED)
        body = {
            "minimum_supported_version": minimum,
            "latest_version": latest,
            "features": {key: key in enabled for key in settings.MOMCARE_APP_FEATURE_KEYS},
            "languages": SUPPORTED_LANGUAGES,
            # The current version of each, published ones included: the code's list
            # alone still said 2026-12-02 after a console publish (11 Dec 2026).
            "consent_text_versions": {
                purpose: versions[-1] for purpose, versions in consents.all_text_versions().items() if versions
            },
            "mobile_refresh_token_days": settings.MOBILE_REFRESH_TOKEN_LIFETIME.days,
            # Filled only when the app says which version it is (X-App-Version);
            # null otherwise, and null for a version string we cannot read.
            "update_required": None,
            "update_available": None,
        }
        mine = parse_version(request.headers.get("X-App-Version", ""))
        min_v, latest_v = parse_version(minimum), parse_version(latest)
        if mine is not None and min_v is not None:
            body["update_required"] = _compare(mine, min_v) < 0
        if mine is not None and latest_v is not None:
            body["update_available"] = _compare(mine, latest_v) < 0
        return Response(body)
