"""Patient instructions (one-way) and weekly tips (Phase 8).

Web (hospital staff, scoped to the caller's hospital first):
``GET|POST /api/pregnancies/{id}/instructions/`` (the full history, withdrawn
ones included) and ``DELETE /api/pregnancies/{id}/instructions/{instruction_id}/``
(withdraw: kept, hidden from her). Writing is ``IsClinician``: an instruction
is clinical advice, and a hospital administrator is not required to be a
clinician (the same reasoning as alert acknowledgement).

Mobile (hers): ``GET /api/my-instructions/``, ``POST /api/my-instructions/{id}/read/``
and ``GET /api/my-tips/?week=``. **No reply endpoint exists, on purpose.**

Phase 20: ``GET /api/my-weekly-content/`` -- this week's and next week's
pregnancy (or postnatal) content, with a signed link to its Urdu recording when
one exists. Tips and weekly content are overridable content (``core/content``).
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsClinician, IsPatient
from momcare_platform.modules.pregnancy.guidance import services
from momcare_platform.modules.pregnancy.guidance.api.serializers import (
    InstructionCreateSerializer,
    InstructionSerializer,
    MyInstructionSerializer,
)
from momcare_platform.modules.pregnancy.guidance.models import PatientInstruction, WeeklyContent
from momcare_platform.modules.pregnancy.shared import PREGNANCY_NOT_FOUND, HerView, StaffScopedView, as_uuid

NOT_FOUND = {"detail": "Instruction not found."}


class InstructionListCreateView(StaffScopedView):
    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticated(), IsClinician()]
        return super().get_permissions()

    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        queryset = (
            self.scope_to_organization(PatientInstruction.objects.filter(pregnancy=pregnancy))
            .prefetch_related("created_by")
            .order_by("-created_at", "id")
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(InstructionSerializer(page, many=True).data)

    def post(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = InstructionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instruction = services.create_instruction(
            pregnancy,
            category=serializer.validated_data["category"],
            text=serializer.validated_data["text"],
            by=request.user,
        )
        return Response(InstructionSerializer(instruction).data, status=status.HTTP_201_CREATED)


class InstructionDetailView(StaffScopedView):
    def get_permissions(self):
        if self.request.method == "DELETE":
            return [IsAuthenticated(), IsClinician()]
        return super().get_permissions()

    def get_instruction(self, pregnancy_id, instruction_id):
        pregnancy_pk, pk = as_uuid(pregnancy_id), as_uuid(instruction_id)
        if pregnancy_pk is None or pk is None:
            return None
        return (
            self.scope_to_organization(PatientInstruction.objects.all())
            .filter(pk=pk, pregnancy_id=pregnancy_pk)
            .prefetch_related("created_by")
            .first()
        )

    def get(self, request, pregnancy_id, instruction_id):
        instruction = self.get_instruction(pregnancy_id, instruction_id)
        if instruction is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(InstructionSerializer(instruction).data)

    def delete(self, request, pregnancy_id, instruction_id):
        instruction = self.get_instruction(pregnancy_id, instruction_id)
        if instruction is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if instruction.is_active:
            instruction.deactivate(by=request.user, reason=str(request.data.get("reason", ""))[:500])
        return Response(status=status.HTTP_204_NO_CONTENT)


class MyInstructionListView(HerView):
    def get(self, request):
        queryset = (
            self.her_rows(PatientInstruction.objects.filter(is_active=True))
            .prefetch_related("created_by")
            .order_by("-created_at", "id")
        )
        if request.query_params.get("unread") in ("true", "1"):
            queryset = queryset.filter(read_at__isnull=True)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(MyInstructionSerializer(page, many=True).data)


class MyInstructionReadView(HerView):
    def post(self, request, instruction_id):
        pk = as_uuid(instruction_id)
        instruction = (
            self.her_rows(PatientInstruction.objects.filter(is_active=True)).filter(pk=pk).first() if pk else None
        )
        if instruction is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(MyInstructionSerializer(services.mark_read(instruction)).data)


class MyTipsView(HerView):
    """This week's tips. ``?week=`` (1-42) looks at another week, so the app
    can show what is coming; without it, her current gestational week."""

    permission_classes = [IsAuthenticated, IsPatient]

    def get(self, request):
        raw = request.query_params.get("week")
        week: int | None
        if raw:
            try:
                week = int(raw)
            except ValueError:
                week = -1
            if not 1 <= week <= 42:
                return Response({"week": ["A week from 1 to 42."]}, status=status.HTTP_400_BAD_REQUEST)
        else:
            pregnancy = self.her_pregnancy()
            if pregnancy is not None and pregnancy.delivered_on is not None:
                # Pregnancy tips are antenatal content, as on her home.
                return Response({"week": None, "tips": [], "detail": "Pregnancy tips end once your baby is born."})
            week = services.current_week(pregnancy)
        if week is None:
            return Response({"week": None, "tips": [], "detail": "Your hospital has not recorded your due date yet."})
        return Response(
            {
                "week": week,
                # Phase 20: the seeded tips with their published overrides.
                "tips": services.tips_for_week(min(max(week, 1), 42)),
                "notice": "General information, not medical advice for you. Not reviewed by an obstetrician.",
            }
        )


WEEKLY_NOTICE = (
    "General information, not medical advice for you. Not reviewed by an obstetrician. The Urdu text is an "
    "unreviewed translation."
)


class MyWeeklyContentView(FeatureGatedView, HerView):
    """This week's and next week's content for her stage: pregnancy weeks
    4-42 from her EDD, postnatal weeks 1-6 from her birth. ``?stage=`` and
    ``?week=`` look at another week. A week without content is ``null``."""

    permission_classes = [IsAuthenticated, IsPatient]
    feature_key = "weekly_content"

    def get(self, request):
        stage = request.query_params.get("stage") or None
        raw = request.query_params.get("week")
        if stage is not None and stage not in WeeklyContent.WEEKS:
            return Response({"stage": ["pregnancy or postnatal."]}, status=status.HTTP_400_BAD_REQUEST)
        if raw:
            try:
                week = int(raw)
            except ValueError:
                week = -1
            stage = stage or WeeklyContent.STAGE_PREGNANCY
            low, high = WeeklyContent.WEEKS[stage]
            if not low <= week <= high:
                return Response({"week": [f"A week from {low} to {high}."]}, status=status.HTTP_400_BAD_REQUEST)
        else:
            if stage is not None:
                return Response({"week": ["Give the week with the stage."]}, status=status.HTTP_400_BAD_REQUEST)
            pregnancy = self.her_pregnancy()
            if pregnancy is None:
                return Response(
                    {
                        "stage": None,
                        "week": None,
                        "this_week": None,
                        "next_week": None,
                        "detail": "Your weekly content starts once your hospital enrols your pregnancy.",
                        "notice": WEEKLY_NOTICE,
                    }
                )
            her_stage, her_week = services.her_week(pregnancy)
            if her_stage is None or her_week is None:
                return Response(
                    {
                        "stage": None,
                        "week": None,
                        "this_week": None,
                        "next_week": None,
                        "detail": "Your hospital has not recorded your due date yet.",
                        "notice": WEEKLY_NOTICE,
                    }
                )
            stage, week = her_stage, her_week
            if stage == WeeklyContent.STAGE_POSTNATAL and not services.baby_born_alive(pregnancy):
                return Response(
                    {
                        "stage": stage,
                        "week": week,
                        "this_week": None,
                        "next_week": None,
                        "detail": "Your care team will talk with you about your recovery.",
                        "notice": WEEKLY_NOTICE,
                    }
                )
        this_week, next_week = services.weekly_entries(stage, week, request=request)
        return Response(
            {
                "stage": stage,
                "week": week,
                "this_week": this_week,
                "next_week": next_week,
                "notice": WEEKLY_NOTICE,
            }
        )
