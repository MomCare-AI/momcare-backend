"""Her app's companions (Phase 19, design P1-P3).

Mobile (hers):

- ``GET|POST /api/my-fetal-movements/`` -- her baby-movement log (enrolled,
  from 24 weeks, until the birth). "Less than usual" or "none" always files
  the reduced-movement danger sign (the High symptom alert). Feature
  ``fetal_movements``.
- ``GET|POST /api/my-contractions/`` -- her saved contraction-timer sessions
  (arithmetic only, no alert). Feature ``contraction_timer``.
- ``GET|PUT /api/my-birth-plan/`` -- her birth plan (before enrolment too).
  Feature ``birth_plan``.
- ``GET /api/meta/fetal-movement-guidance/``, ``GET /api/meta/labour-guidance/``
  -- the sourced text (any signed-in account).

Web (hospital staff, scoped to the caller's hospital before every lookup, so
another hospital's pregnancy is a 404):

- ``GET /api/pregnancies/{id}/fetal-movements/``
- ``GET /api/pregnancies/{id}/contraction-sessions/``
- ``GET /api/pregnancies/{id}/birth-plan/`` and ``POST .../birth-plan/review/``
  (clinicians).

Everything she writes is hers to write; staff only read (and mark the plan
reviewed).
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsClinician, IsPatient
from momcare_platform.modules.pregnancy.companion import guidance, services
from momcare_platform.modules.pregnancy.companion.api.serializers import (
    BirthPlanInputSerializer,
    BirthPlanReviewSerializer,
    ContractionSessionInputSerializer,
    MovementLogInputSerializer,
)
from momcare_platform.modules.pregnancy.companion.models import BirthPlan, ContractionSession, FetalMovementLog
from momcare_platform.modules.pregnancy.shared import (
    ENROLMENT_REQUIRED,
    PREGNANCY_NOT_FOUND,
    HerView,
    StaffScopedView,
)

NO_PLAN = {"detail": "She has not written a birth plan for this pregnancy yet.", "code": "no_birth_plan"}


def _sync_status(created: bool) -> str:
    return "created" if created else "duplicate"


# ── Meta ──────────────────────────────────────────────────────────────────────


class FetalMovementGuidanceView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(guidance.movement_guidance_payload())


class LabourGuidanceView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(guidance.labour_guidance_payload())


# ── Hers ──────────────────────────────────────────────────────────────────────


class MyFetalMovementListCreateView(FeatureGatedView, HerView):
    feature_key = "fetal_movements"

    def get(self, request):
        queryset = (
            self.her_rows(FetalMovementLog.objects.all())
            .select_related("pregnancy__patient__organization", "pregnancy__patient__location__organization")
            .order_by("-started_at", "id")
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([services.movement_payload(log, for_her=True) for log in page])

    def post(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = MovementLogInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            log, created = services.log_movements(pregnancy, serializer.validated_data, by=request.user)
        except services.CompanionError as exc:
            return Response(exc.body(), status=exc.status)
        body = {**services.movement_payload(log, for_her=True), "sync_status": _sync_status(created)}
        return Response(body, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class MyContractionListCreateView(FeatureGatedView, HerView):
    feature_key = "contraction_timer"

    def get(self, request):
        queryset = (
            self.her_rows(ContractionSession.objects.all())
            .select_related("pregnancy__patient__organization", "pregnancy__patient__location__organization")
            .order_by("-started_at", "id")
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([services.contraction_payload(s, for_her=True) for s in page])

    def post(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = ContractionSessionInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            session, created = services.save_contractions(pregnancy, serializer.validated_data, by=request.user)
        except services.CompanionError as exc:
            return Response(exc.body(), status=exc.status)
        body = {**services.contraction_payload(session, for_her=True), "sync_status": _sync_status(created)}
        return Response(body, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class MyBirthPlanView(FeatureGatedView, APIView):
    """Hers, before enrolment too: read and written under the bypass, keyed on
    her own account (``services.current_plan``)."""

    feature_key = "birth_plan"
    permission_classes = [IsAuthenticated, IsPatient]

    def get(self, request):
        plan, _pregnancy = services.current_plan(request.user)
        return Response(services.plan_payload(plan, for_her=True))

    def put(self, request):
        serializer = BirthPlanInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            plan, created = services.save_plan(request.user, serializer.validated_data)
        except services.CompanionError as exc:
            return Response(exc.body(), status=exc.status)
        return Response(
            services.plan_payload(plan, for_her=True),
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


# ── Staff ─────────────────────────────────────────────────────────────────────


class _StaffPregnancyView(FeatureGatedView, StaffScopedView):
    organization_lookup = "organization"

    def list_rows(self, request, pregnancy_id, model, payload):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        queryset = (
            self.scope_to_organization(model.objects.filter(pregnancy=pregnancy))
            # Her branch: the gestation is counted on her local day (its zone).
            .select_related("pregnancy__patient__location__organization")
            .order_by("-started_at", "id")
        )
        if model is FetalMovementLog:
            queryset = queryset.select_related("symptom_report")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([payload(row, for_her=False) for row in page])


class PregnancyFetalMovementListView(_StaffPregnancyView):
    feature_key = "fetal_movements"

    def get(self, request, pregnancy_id):
        return self.list_rows(request, pregnancy_id, FetalMovementLog, services.movement_payload)


class PregnancyContractionListView(_StaffPregnancyView):
    feature_key = "contraction_timer"

    def get(self, request, pregnancy_id):
        return self.list_rows(request, pregnancy_id, ContractionSession, services.contraction_payload)


class PregnancyBirthPlanView(_StaffPregnancyView):
    feature_key = "birth_plan"

    def plan(self, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return None, Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        plan = self.scope_to_organization(BirthPlan.objects.filter(pregnancy=pregnancy)).first()
        if plan is None:
            return None, Response(NO_PLAN, status=status.HTTP_404_NOT_FOUND)
        return plan, None

    def get(self, request, pregnancy_id):
        plan, error = self.plan(pregnancy_id)
        if error is not None:
            return error
        return Response(services.plan_payload(plan, for_her=False))


class PregnancyBirthPlanReviewView(PregnancyBirthPlanView):
    permission_classes = [IsAuthenticated, IsClinician]
    http_method_names = ["post", "options"]

    def post(self, request, pregnancy_id):
        plan, error = self.plan(pregnancy_id)
        if error is not None:
            return error
        serializer = BirthPlanReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.review_plan(plan, by=request.user, note=serializer.validated_data.get("note") or "")
        return Response(services.plan_payload(plan, for_her=False))
