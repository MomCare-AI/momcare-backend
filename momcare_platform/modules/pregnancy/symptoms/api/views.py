"""Symptom report endpoints (Phase 8, MC-026).

Web (hospital staff, scoped to the caller's hospital before every lookup):
``GET /api/symptom-reports/`` (``?patient=``, ``?pregnancy=``, ``?severity=``,
``?from=``/``?to=`` dates, ``?assigned_to=me``) and
``GET /api/symptom-reports/{id}/``. Staff never write a report: it is her
account of how she feels. The alert it raised is answered on the alert.

Mobile (hers): ``GET /api/meta/danger-signs/`` (the list, en/ur),
``GET|POST /api/my-symptoms/`` and ``GET /api/my-symptoms/{id}/``. Posting
needs her enrolled pregnancy (D18).
"""

from __future__ import annotations

from datetime import datetime, time

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.scoping import scope_to_assigned_staff
from momcare_platform.modules.pregnancy.shared import (
    ENROLMENT_REQUIRED,
    HerView,
    StaffScopedView,
    as_uuid,
    parse_day,
)
from momcare_platform.modules.pregnancy.symptoms import catalogue, services
from momcare_platform.modules.pregnancy.symptoms import content as symptom_content
from momcare_platform.modules.pregnancy.symptoms.api.serializers import (
    MySymptomReportSerializer,
    SymptomReportCreateSerializer,
    SymptomReportSerializer,
)
from momcare_platform.modules.pregnancy.symptoms.models import SymptomReport

NOT_FOUND = {"detail": "Symptom report not found."}


class DangerSignCatalogueView(APIView):
    """``?phase=antenatal|postnatal|newborn`` (Phase 18); none = antenatal."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        phase = request.query_params.get("phase") or None
        if phase is not None and phase not in catalogue.PHASES:
            return Response(
                {"phase": [f"Choose one of: {', '.join(catalogue.PHASES)}."]}, status=status.HTTP_400_BAD_REQUEST
            )
        # Phase 20: with the published wording overrides (labels and advice).
        return Response(catalogue.catalogue_payload(phase, symptom_content.display()))


class SymptomReportStaffView(StaffScopedView):
    def reports(self):
        return self.scope_to_organization(SymptomReport.objects.all()).select_related("patient", "alert")


class SymptomReportListView(SymptomReportStaffView):
    def get(self, request):
        queryset = self.reports()
        params = request.query_params
        for name in ("patient", "pregnancy"):
            if params.get(name):
                pk = as_uuid(params[name])
                queryset = queryset.filter(**{f"{name}_id": pk}) if pk else queryset.none()
        if params.get("severity"):
            queryset = queryset.filter(severity=params["severity"])
        tz = timezone.get_current_timezone()
        for name, lookup, at in (("from", "reported_at__gte", time.min), ("to", "reported_at__lte", time.max)):
            day, error = parse_day(params.get(name), field=name)
            if error:
                return error
            if day:
                queryset = queryset.filter(**{lookup: datetime.combine(day, at, tzinfo=tz)})
        queryset = scope_to_assigned_staff(queryset, request, path_prefix="pregnancy__")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-reported_at", "id"), request, view=self)
        return paginator.get_paginated_response(SymptomReportSerializer(page, many=True).data)


class SymptomReportDetailView(SymptomReportStaffView):
    def get(self, request, report_id):
        pk = as_uuid(report_id)
        report = self.reports().filter(pk=pk).first() if pk else None
        if report is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(SymptomReportSerializer(report).data)


class MySymptomListCreateView(HerView):
    def get(self, request):
        queryset = self.her_rows(SymptomReport.objects.all()).order_by("-reported_at", "id")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(
            MySymptomReportSerializer(page, many=True, context={"display": symptom_content.display()}).data
        )

    def post(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = SymptomReportCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            report, created = services.file_report(
                pregnancy,
                signs=serializer.validated_data.get("signs") or [],
                note=serializer.validated_data.get("note") or "",
                by=request.user,
                client_id=serializer.validated_data.get("client_id"),
            )
        except services.SignNotForPhase as exc:
            return Response(
                {"signs": [str(exc)], "code": "sign_not_for_phase", "phase": exc.phase},
                status=status.HTTP_400_BAD_REQUEST,
            )
        body = {
            **MySymptomReportSerializer(report, context={"display": symptom_content.display()}).data,
            "sync_status": "created" if created else "duplicate",
        }
        return Response(body, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class MySymptomDetailView(HerView):
    def get(self, request, report_id):
        pk = as_uuid(report_id)
        report = self.her_rows(SymptomReport.objects.all()).filter(pk=pk).first() if pk else None
        if report is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        # The published danger-sign wording, as on her list and the POST answer.
        return Response(MySymptomReportSerializer(report, context={"display": symptom_content.display()}).data)
