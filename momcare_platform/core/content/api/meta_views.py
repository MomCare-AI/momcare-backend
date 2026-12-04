"""Public reads of server-held content (Phase 20).

- ``GET /api/meta/consent-texts/?purpose=&language=`` -- public (no sign-in:
  she reads a consent's wording before she signs up). Every text version of
  each purpose: the code's versions (wording held in the apps, ``source:
  app``) and the published server-side versions with their wording. The last
  version is current; it is the one ``my-consents`` reports as
  ``current_text_version``.
- ``GET /api/meta/crisis-helplines/?country=&language=`` -- any signed-in
  account: a country's approved crisis helplines (``null`` until a platform
  admin has entered and approved them; nothing is ever seeded).
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.content import public
from momcare_platform.core.geo.api.views import MetaView

LANGUAGES = ("en", "ur")


def _language(request):
    language = (request.query_params.get("language") or "").strip() or None
    if language is not None and language not in LANGUAGES:
        return None, Response({"language": ["en or ur."]}, status=status.HTTP_400_BAD_REQUEST)
    return language, None


class ConsentTextListView(MetaView):
    def get(self, request):
        """Consent text versions and their wording, per purpose."""
        from momcare_platform.core.patients import consents  # noqa: PLC0415

        language, error = _language(request)
        if error:
            return error
        purpose = (request.query_params.get("purpose") or "").strip()
        if purpose and purpose not in consents.PURPOSES:
            return Response(
                {"purpose": [f"One of: {', '.join(consents.PURPOSES)}."]}, status=status.HTTP_400_BAD_REQUEST
            )
        purposes = [purpose] if purpose else list(consents.PURPOSES)
        rows = public.consent_texts(purposes, consents.PURPOSE_LABELS, language=language)
        return Response(
            {
                "count": len(rows),
                "results": rows,
                "notice": "The Urdu wording of server-held texts is a translation; the English text is the reference.",
            }
        )


class CrisisHelplineView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        """A country's approved crisis helplines (``?country=`` ISO code;
        default: the caller's hospital's country)."""
        language, error = _language(request)
        if error:
            return error
        country = (request.query_params.get("country") or "").strip().upper()
        if not country:
            country = _caller_country(request.user)
        if country and (len(country) != 2 or not country.isalpha()):
            return Response({"country": ["An ISO alpha-2 country code, e.g. PK."]}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {"country_code": country or None, "helplines": public.helplines_for(country, language=language)}
        )


def _caller_country(user) -> str:
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    org_id = getattr(user, "organization_id", None)
    if org_id is None:
        return ""
    # Her own hospital's country only (the filter is the scope).
    with bypass_rls():
        return Organization.objects.filter(pk=org_id).values_list("country_code", flat=True).first() or ""
