"""Camp screening in the NGO portal (Phase 22, design N5):
``/api/ngo/camps/{id}/screenings/`` and ``.../screenings/summary/``.

``IsNgoMember`` (the NGO's admin and coordinators; field workers send the same
records as ``camp_screening`` items of the field sync). Scoped to the caller's
NGO before any lookup: another NGO's camp is a 404, another NGO's woman a
rejected item. Entry is a batch (the field sync's own handler, so the portal
and the app follow one rule set): each item names a woman of the register
(``member``) or is an anonymous walk-in (``walk_in: true``).
"""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Prefetch
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common import sync
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsNgoMember
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin
from momcare_platform.modules.pregnancy.community import camps
from momcare_platform.modules.pregnancy.community.models import CommunityReferral, ScreeningResult
from momcare_platform.modules.pregnancy.community.sync import FieldSync

CAMP_NOT_FOUND = {"detail": "Health camp not found."}


class CampScreeningItemSerializer(serializers.Serializer):
    """Schema only: one woman's measurements at the camp."""

    client_id = serializers.UUIDField()
    member = serializers.UUIDField(required=False)
    walk_in = serializers.BooleanField(required=False)
    measured_at = serializers.DateTimeField()
    systolic_bp = serializers.IntegerField(required=False)
    diastolic_bp = serializers.IntegerField(required=False)
    heart_rate = serializers.IntegerField(required=False)
    body_temp_f = serializers.DecimalField(max_digits=4, decimal_places=1, required=False)
    hemoglobin = serializers.DecimalField(max_digits=4, decimal_places=1, required=False)
    blood_glucose = serializers.DecimalField(max_digits=5, decimal_places=1, required=False)
    glucose_context = serializers.CharField(required=False)
    corrects = serializers.UUIDField(required=False)


class CampScreeningBatchSerializer(serializers.Serializer):
    items = CampScreeningItemSerializer(many=True)


class CampScreeningBase(NgoScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsNgoMember]

    def get_camp(self, camp_id):
        from momcare_platform.modules.pregnancy.outreach.models import HealthCamp  # noqa: PLC0415

        try:
            return self.scope_to_ngo(HealthCamp.objects.all()).get(pk=camp_id)
        except HealthCamp.DoesNotExist, DjangoValidationError, ValueError:
            return None


class CampScreeningListView(CampScreeningBase):
    """``GET /api/ngo/camps/{id}/screenings/`` -- the camp's screenings, newest
    first (``?level=low|medium|high``, ``?walk_in=true|false``): values, level,
    the rules crossed, who was screened (a register member, or a walk-in), who
    measured, and the referral sent on it. ``POST {items: [...]}`` (≤ 100):
    each ``{client_id, member | walk_in: true, measured_at, systolic_bp?,
    diastolic_bp?, heart_rate?, body_temp_f?, hemoglobin?, blood_glucose?,
    glucose_context?, corrects?}`` answers ``created | duplicate | rejected``
    with its level, what to do, and -- for a named woman with a Medium/High
    result -- the referral's prefill (a person sends it)."""

    def get(self, request, camp_id):
        camp = self.get_camp(camp_id)
        if camp is None:
            return Response(CAMP_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        queryset = (
            ScreeningResult.objects.filter(camp=camp)
            .select_related("member", "worker")
            .prefetch_related(Prefetch("referrals", queryset=CommunityReferral.objects.order_by("-sent_at")))
            .order_by("-measured_at", "-id")
        )
        params = request.query_params
        if params.get("level") in ("low", "medium", "high"):
            queryset = queryset.filter(level=params["level"])
        if params.get("walk_in") in ("true", "false"):
            queryset = queryset.filter(member__isnull=params["walk_in"] == "true")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([camps.screening_row(s) for s in page])

    @extend_schema(request=CampScreeningBatchSerializer)
    def post(self, request, camp_id):
        camp = self.get_camp(camp_id)
        if camp is None:
            return Response(CAMP_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        items, error = sync.read_batch(request)
        if error is not None:
            return error
        field = FieldSync(request.user)

        def handle(item: dict) -> sync.ItemResult:
            if item.get("type") not in (None, "camp_screening"):
                raise ValidationError({"type": ["This endpoint takes camp screenings only."]})
            # The camp is the URL's; the field sync's own handler does the rest.
            return field.handle({**item, "type": "camp_screening", "camp": str(camp.pk)})

        return Response(sync.results_payload(sync.apply_batch(items, handle)))


class CampScreeningSummaryView(CampScreeningBase):
    """``GET /api/ngo/camps/{id}/screenings/summary/`` -- the camp report's
    screening figures: screened (women of the register and walk-ins), out of
    range, "refer today", referred and enrolled. Counts of people, 1-4 shown as
    "<5"."""

    def get(self, request, camp_id):
        camp = self.get_camp(camp_id)
        if camp is None:
            return Response(CAMP_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(
            {
                "camp": {"id": str(camp.pk), "title": camp.title, "status": camp.status, "starts_at": camp.starts_at},
                **camps.camp_summary(camp),
            }
        )
