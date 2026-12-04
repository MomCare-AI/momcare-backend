"""Her app's view of the NGOs that hold a record of her (Phase 21, design N1).

She has no NGO tenant, so these read under the bypass and **always filter on
her own account** (``CommunityMember.user = request.user``) -- the
EmergencyContact pattern. A record is hers only once she linked it herself, by
entering the six-digit code a field worker showed her. She sees what the NGO
holds about her and its visits, and she can give or withdraw her NGO-side
consent herself (withdrawing ``community_outreach`` removes her details from
the NGO's register at once).
"""

from __future__ import annotations

from django.conf import settings
from django.db import transaction
from django.db.models import Prefetch
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common import sync
from momcare_platform.core.common.permissions import IsPatient
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.throttling import AUTH_THROTTLES
from momcare_platform.modules.pregnancy.community import referrals, services
from momcare_platform.modules.pregnancy.community.api.field_views import error_response
from momcare_platform.modules.pregnancy.community.api.serializers import HerConsentSerializer, LinkCodeSerializer
from momcare_platform.modules.pregnancy.community.models import (
    METHOD_APP,
    VIA_HER_APP,
    CommunityMember,
    CommunityReferral,
    HomeVisit,
    ScreeningResult,
)
from momcare_platform.modules.pregnancy.symptoms import catalogue

NOT_FOUND = {"detail": "Record not found."}


def her_records(user):
    """Her linked records (call inside ``bypass_rls()``)."""
    return CommunityMember.objects.filter(user=user).select_related("ngo", "admin1", "admin2")


def her_payload(member: CommunityMember) -> dict:
    """One NGO's record of her, as her app shows it: who holds it, what it
    holds, its visits (when, who, what was found, what was advised and
    measured) and where it referred her. Read under the bypass by the caller."""
    visits = (
        HomeVisit.objects.filter(member=member)
        .select_related("worker")
        .prefetch_related(Prefetch("screenings", queryset=ScreeningResult.objects.order_by("created_at")))
        .order_by("-visited_at")
    )
    return {
        "id": str(member.pk),
        "ngo": {"name": member.ngo.name, "badge": member.ngo.badge, "phone": member.ngo.phone},
        "linked_at": member.linked_at,
        "record": {
            "name": member.name,
            "phone": member.phone,
            "area": services.area_payload(member),
            "age_years": member.age_years,
            "date_of_birth": member.date_of_birth,
            "expected_delivery_month": member.expected_delivery_month.strftime("%Y-%m")
            if member.expected_delivery_month
            else None,
            "home_location_kept": member.home_latitude is not None,
        },
        "consents": services.consent_states(member),
        "visits": [
            {
                "visited_at": visit.visited_at,
                "worker": visit.worker.first_name or "Health worker",
                "danger_signs": [
                    catalogue.SIGNS_BY_CODE[c].label_en for c in visit.danger_signs if c in catalogue.SIGNS_BY_CODE
                ],
                "advice": services.FIELD_ADVICE.get(visit.danger_severity),
                "outcome": visit.outcome,
                "measurements": [
                    {
                        "measured_at": s.measured_at,
                        "values": services.screening_payload(s)["values"],
                        "level": s.level or None,
                        "measured_by": member.ngo.name,
                    }
                    for s in visit.screenings.all()
                ],
            }
            for visit in visits
        ],
        "referrals": [
            {
                "hospital": r.hospital_name,
                "urgency": r.urgency,
                "status": r.status,
                "status_label": r.get_status_display(),
                "sent_at": r.sent_at,
            }
            for r in CommunityReferral.objects.filter(member=member).order_by("-sent_at")
        ],
        # Phase 22: what the NGO measured at its camps and what it handed her.
        "camp_screenings": [
            {
                "measured_at": s.measured_at,
                "camp": s.camp.title if s.camp is not None else None,
                "values": services.screening_payload(s)["values"],
                "level": s.level or None,
                "measured_by": member.ngo.name,
            }
            for s in ScreeningResult.objects.filter(member=member, context=ScreeningResult.CONTEXT_CAMP)
            .select_related("camp")
            .order_by("-measured_at")
        ],
        "supplies_received": [
            {
                "item": m.item.name,
                "quantity": m.quantity,
                "unit": m.item.unit,
                "received_at": m.occurred_at,
                "note": "A programme record of what the NGO handed you, not a prescription.",
            }
            for m in _supplies_for(member)
        ],
    }


def _supplies_for(member: CommunityMember):
    from momcare_platform.modules.pregnancy.supplies.models import StockMovement  # noqa: PLC0415

    return (
        StockMovement.objects.filter(member=member, kind=StockMovement.KIND_DISTRIBUTE)
        .select_related("item")
        .order_by("-occurred_at")
    )


def her_community_export(user) -> list[dict]:
    """Her linked records for her data export (``privacy/data_export.py``)."""
    with bypass_rls():
        return [her_payload(member) for member in her_records(user)]


class HerCommunityView(APIView):
    permission_classes = [IsAuthenticated, IsPatient]


class MyCommunityView(HerCommunityView):
    """``GET /api/my-community/`` -- every NGO record linked to her app, and
    the current wording versions of the NGO consents (for ``consent``)."""

    def get(self, request):
        with transaction.atomic(), bypass_rls():
            records = [her_payload(member) for member in her_records(request.user)]
        return Response(
            {
                "count": len(records),
                "results": records,
                "consent_text_versions": {
                    purpose: versions[-1]
                    for purpose, versions in settings.MOMCARE_COMMUNITY_CONSENT_TEXT_VERSIONS.items()
                    if purpose != referrals.CONSENT_PURPOSE
                },
            }
        )


class MyCommunityLinkView(HerCommunityView):
    """``POST /api/my-community/link/ {code}`` -- the six-digit code a field
    worker showed her: her app joins that NGO record. Single-use, short-lived
    and throttled like sign-in (six digits are guessable at scale)."""

    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        serializer = LinkCodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            member = services.link_by_code(request.user, serializer.validated_data["code"])
        except services.CommunityError as exc:
            return error_response(exc)
        with transaction.atomic(), bypass_rls():
            body = her_payload(her_records(request.user).get(pk=member.pk))
        return Response(body, status=status.HTTP_201_CREATED)


class MyCommunityConsentView(HerCommunityView):
    """``PUT /api/my-community/{id}/consent/ {purpose, status, text_version}``
    -- her own answer, recorded as given in her app."""

    def put(self, request, member_id):
        serializer = HerConsentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        pk = sync.parse_client_id(member_id)
        with transaction.atomic(), bypass_rls():
            member = her_records(request.user).filter(pk=pk).first() if pk else None
            if member is None:
                return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
            try:
                services.record_consent(
                    member,
                    purpose=data["purpose"],
                    status=data["status"],
                    text_version=data["text_version"],
                    method=METHOD_APP,
                    by=request.user,
                    via=VIA_HER_APP,
                )
            except services.CommunityError as exc:
                return error_response(exc)
            member = CommunityMember.objects.select_related("ngo", "admin1", "admin2").get(pk=member.pk)
            if member.user_id != request.user.pk:
                # She withdrew community_outreach: the NGO no longer holds who
                # she is, and the record is no longer linked to her app.
                return Response({"detail": "Your details were removed from this NGO's records.", "unlinked": True})
            return Response(her_payload(member))
