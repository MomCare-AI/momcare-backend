"""The receiving hospital's community-referral inbox (Phase 21, design N2).

``/api/community-referrals/``: hospital staff, scoped to the caller's hospital
before any lookup (``to_organization``; another hospital's referral is a 404),
with RLS on ``app.current_org_id`` underneath. Gated by the hospital's
``community_referrals`` switch (403 ``feature_disabled`` when off).

Reach: the hospital admin sees every referral; other staff those for a branch
they work at, and those that named no branch. Working a referral (acknowledge,
outcome) is the hospital admin's or a care manager's; clinicians read.
Enrolling her is the onboarding form: ``POST /api/patients/`` with
``community_referral`` (pre-filled from ``prefill`` here).
"""

from __future__ import annotations

from django.conf import settings
from django.db.models import Q
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common import sync
from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsCareManager, IsHospitalAdmin, IsHospitalStaff
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin, user_location_ids
from momcare_platform.modules.pregnancy.community import referrals
from momcare_platform.modules.pregnancy.community.api.field_views import error_response
from momcare_platform.modules.pregnancy.community.api.serializers import OutcomeSerializer
from momcare_platform.modules.pregnancy.community.models import CommunityReferral, CommunityReferralLink
from momcare_platform.modules.pregnancy.community.services import CommunityError

NOT_FOUND = {"detail": "Referral not found."}


class HospitalReferralView(FeatureGatedView, OrganizationScopedQuerysetMixin, APIView):
    feature_key = referrals.FEATURE
    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "to_organization"

    def referrals(self):
        queryset = self.scope_to_organization(CommunityReferral.objects.all())
        user = self.request.user
        if user.role_code != settings.ROLE_HOSPITAL_ADMIN and not user.is_superuser:
            queryset = queryset.filter(Q(to_location__isnull=True) | Q(to_location_id__in=user_location_ids(user)))
        return queryset

    def get_referral(self, referral_id):
        pk = sync.parse_client_id(referral_id)
        return self.referrals().filter(pk=pk).first() if pk else None

    def links(self, referral_ids) -> dict:
        return dict(
            CommunityReferralLink.objects.filter(
                organization_id=self.request.user.organization_id, referral_id__in=referral_ids
            ).values_list("referral_id", "patient_id")
        )


class CommunityReferralListView(HospitalReferralView):
    """``GET /api/community-referrals/`` -- newest first; ``?status=`` (or
    ``open`` for sent/received/contacted), ``?urgency=``."""

    def get(self, request):
        params = request.query_params
        queryset = self.referrals().order_by("-sent_at", "-id")
        wanted = params.get("status")
        if wanted == "open":
            queryset = queryset.filter(status__in=CommunityReferral.OPEN_STATUSES)
        elif wanted in dict(CommunityReferral.STATUS_CHOICES):
            queryset = queryset.filter(status=wanted)
        if params.get("urgency") in ("emergency", "urgent", "routine"):
            queryset = queryset.filter(urgency=params["urgency"])
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        links = self.links([r.pk for r in page])
        return paginator.get_paginated_response(
            [referrals.hospital_payload(r, patient_id=links.get(r.pk)) for r in page]
        )


class CommunityReferralDetailView(HospitalReferralView):
    """``GET /api/community-referrals/{id}/`` -- the summary the NGO sent (its
    screening labelled as the NGO's: measure again), the events, and the
    onboarding form's ``prefill``. Reading does not change the status;
    ``acknowledge`` does."""

    def get(self, request, referral_id):
        referral = self.get_referral(referral_id)
        if referral is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        links = self.links([referral.pk])
        return Response(referrals.hospital_payload(referral, detail=True, patient_id=links.get(referral.pk)))


class _WorkView(HospitalReferralView):
    permission_classes = [IsAuthenticated, IsHospitalAdmin | IsCareManager]


class CommunityReferralAcknowledgeView(_WorkView):
    """``POST /api/community-referrals/{id}/acknowledge/`` -- received (the NGO
    sees "received by the hospital")."""

    def post(self, request, referral_id):
        referral = self.get_referral(referral_id)
        if referral is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            referral = referrals.acknowledge(referral, by=request.user)
        except CommunityError as exc:
            return error_response(exc)
        return Response(referrals.hospital_payload(self.get_referral(referral.pk), detail=True))


class CommunityReferralOutcomeView(_WorkView):
    """``POST /api/community-referrals/{id}/outcome/ {outcome, reason?}`` --
    ``contacted`` (no reason), ``not_enrolled`` / ``did_not_attend`` /
    ``closed`` with a reason **category** (the only thing the NGO reads back;
    no free text crosses). Enrolment is ``POST /api/patients/`` with
    ``community_referral``. ``did_not_attend`` opens a follow-up task for the
    NGO's coordinators."""

    def post(self, request, referral_id):
        referral = self.get_referral(referral_id)
        if referral is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = OutcomeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            referral = referrals.record_outcome(
                referral, by=request.user, outcome=data["outcome"], reason=data["reason"]
            )
        except CommunityError as exc:
            return error_response(exc)
        return Response(referrals.hospital_payload(self.get_referral(referral.pk), detail=True))
