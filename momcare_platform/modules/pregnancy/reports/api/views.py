"""Reports API (Phase 12): web ``Reports`` folder.

- ``GET  /api/reports/executive/?from=&to=&location=``
- ``GET  /api/reports/anc-indicators/?from=&to=&location=``
- ``GET  /api/reports/alert-response/?from=&to=&location=&group_by=`` (Phase 17)
- ``POST /api/reports/exports/`` {report, format, filters} -> 202
- ``GET  /api/reports/exports/`` (the caller's own) and ``/exports/{id}/``
- ``GET  /api/reports/population-insight/`` (clinicians: their own patients)

Reach: see ``scope.py`` (hospital admin: the hospital, optionally one branch;
location manager: their branches; others 403). Exports and insights are
scoped to the caller's hospital *and* to the caller before any lookup, so
another hospital's -- or a colleague's -- id is a 404.
"""

from __future__ import annotations

import zoneinfo
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsClinician, IsHospitalStaff, user_role_code
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin
from momcare_platform.core.common.tasks import enqueue
from momcare_platform.core.media import links
from momcare_platform.modules.pregnancy.reports import alert_response, anc, executive, exports
from momcare_platform.modules.pregnancy.reports.insight import generate_insight
from momcare_platform.modules.pregnancy.reports.models import PopulationInsight, ReportExport
from momcare_platform.modules.pregnancy.reports.scope import (
    ScopeError,
    managed_location_ids,
    resolve_period,
    resolve_scope,
)
from momcare_platform.modules.pregnancy.shared import as_uuid

NOT_FOUND = {"detail": "Export not found."}
PATIENT_LIST_ADMIN_ONLY = {
    "detail": "The patient list names every patient; only a hospital administrator can export it.",
    "code": "admin_only",
}
# Phase 23 (design A8): the compliance exports name people too.
ADMIN_ONLY_REPORTS = {
    ReportExport.REPORT_PATIENT_LIST: PATIENT_LIST_ADMIN_ONLY,
    ReportExport.REPORT_AUDIT_LOG: {
        "detail": "The access log names staff and records; only a hospital administrator can export it.",
        "code": "admin_only",
    },
    ReportExport.REPORT_CONSENT_REPORT: {
        "detail": "The consent report names every patient; only a hospital administrator can export it.",
        "code": "admin_only",
    },
}
# Reports with no period: they describe the hospital as it is now.
UNDATED_REPORTS = {ReportExport.REPORT_PATIENT_LIST, ReportExport.REPORT_CONSENT_REPORT}


def current_tz():
    tz = timezone.get_current_timezone()
    try:
        return zoneinfo.ZoneInfo(str(tz))
    except zoneinfo.ZoneInfoNotFoundError, ValueError:
        return zoneinfo.ZoneInfo("UTC")


class ReportView(OrganizationScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def get(self, request):
        try:
            scope = resolve_scope(request.user, request.query_params.get("location"))
            period = resolve_period(request.query_params.get("from"), request.query_params.get("to"), tz=current_tz())
        except ScopeError as exc:
            return Response(exc.body(), status=exc.status)
        return Response(self.build_report(scope, period))

    def build_report(self, scope, period):
        raise NotImplementedError


class ExecutiveReportView(ReportView):
    def build_report(self, scope, period):
        return executive.build_executive(scope, period)


class AncIndicatorsView(ReportView):
    def build_report(self, scope, period):
        return anc.build_anc_indicators(scope, period)


class AlertResponseView(ReportView):
    """Alert response times by clinician, location, level or source (Phase 17,
    design C8). Reach exactly as the other reports (``scope.py``)."""

    def get(self, request):
        try:
            self.group_by = alert_response.resolve_group_by(request.query_params.get("group_by"))
        except alert_response.GroupByError as exc:
            return Response({"group_by": [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)
        return super().get(request)

    def build_report(self, scope, period):
        return alert_response.build_alert_response(scope, period, self.group_by)


# ── Exports ──────────────────────────────────────────────────────────────────


class ExportFiltersSerializer(serializers.Serializer):
    # Text, then parsed by resolve_period, so the error names the field the
    # same way the on-screen report does.
    to = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    location = serializers.UUIDField(required=False, allow_null=True)
    # Phase 17: the alert response report's grouping (ignored by the others).
    group_by = serializers.ChoiceField(choices=list(alert_response.GROUP_FIELDS), required=False, allow_null=True)

    def get_fields(self):
        fields = super().get_fields()
        # "from" is a Python keyword: declared here, not as an attribute.
        fields["from"] = serializers.CharField(required=False, allow_blank=True, allow_null=True)
        return fields


class ExportRequestSerializer(serializers.Serializer):
    report = serializers.ChoiceField(choices=ReportExport.REPORT_CHOICES)
    format = serializers.ChoiceField(choices=ReportExport.FORMAT_CHOICES)
    filters = ExportFiltersSerializer(required=False, default=dict)


def export_payload(export: ReportExport, request) -> dict:
    asset = export.asset
    available = (
        export.status == ReportExport.STATUS_READY
        and asset is not None
        and asset.has_file
        and (asset.expires_at is None or asset.expires_at > timezone.now())
    )
    expired = export.status == ReportExport.STATUS_READY and not available
    file = asset if available else None
    if file is not None:
        # The role and branches are checked again now: a requester demoted or
        # moved off the branches since asking gets no link (once per request).
        managed = getattr(request, "_report_managed_locations", None)
        if managed is None and user_role_code(request.user) != settings.ROLE_HOSPITAL_ADMIN:
            managed = managed_location_ids(request.user)
            request._report_managed_locations = managed
        if not exports.requester_may_read(export, request.user, managed=managed):
            file = None
    return {
        "id": str(export.pk),
        "report": export.report,
        "format": export.format,
        "filters": export.filters,
        "status": "expired" if expired else export.status,
        "error": export.error,
        "row_count": export.row_count,
        "created_at": export.created_at,
        "finished_at": export.finished_at,
        "expires_at": file.expires_at if file else None,
        "size_bytes": file.size_bytes if file else None,
        "filename": file.original_filename if file else "",
        # Minted (and audited) only after the scope check found the export,
        # only for the person who asked, only while the file exists.
        "download": links.mint_link(file, request=request) if file else None,
    }


class ReportExportThrottle(UserRateThrottle):
    scope = "report_export"

    def allow_request(self, request, view):
        if request.method != "POST":
            return True
        return super().allow_request(request, view)


class ExportBase(FeatureGatedView, OrganizationScopedQuerysetMixin, APIView):
    feature_key = "report_exports"  # Phase 16 switch

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def mine(self):
        return self.scope_to_organization(ReportExport.objects.filter(requested_by=self.request.user)).select_related(
            "asset"
        )


class ExportListCreateView(ExportBase):
    throttle_classes = [*api_settings.DEFAULT_THROTTLE_CLASSES, ReportExportThrottle]

    def get(self, request):
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(self.mine().order_by("-created_at", "id"), request, view=self)
        return paginator.get_paginated_response([export_payload(e, request) for e in page])

    def post(self, request):
        serializer = ExportRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        filters = data.get("filters") or {}
        location = filters.get("location")
        if data["report"] in ADMIN_ONLY_REPORTS and user_role_code(request.user) != settings.ROLE_HOSPITAL_ADMIN:
            return Response(ADMIN_ONLY_REPORTS[data["report"]], status=status.HTTP_403_FORBIDDEN)
        if data["report"] == ReportExport.REPORT_AUDIT_LOG:
            # A log is for a spreadsheet or an auditor's tool; it has no branch.
            if data["format"] != ReportExport.FORMAT_CSV:
                return Response({"format": ["The access log is exported as CSV."]}, status=status.HTTP_400_BAD_REQUEST)
            if location:
                return Response(
                    {"filters": {"location": ["The access log covers the whole hospital (it has no branch)."]}},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        tz = current_tz()
        try:
            scope = resolve_scope(request.user, location)
            normalised = {"location": str(location) if location else None}
            if data["report"] not in UNDATED_REPORTS:
                period = resolve_period(filters.get("from"), filters.get("to"), tz=tz)
                normalised |= {"from": period.start.isoformat(), "to": period.end.isoformat()}
            if data["report"] == ReportExport.REPORT_ALERT_RESPONSE:
                normalised["group_by"] = alert_response.resolve_group_by(filters.get("group_by"))
        except ScopeError as exc:
            if exc.field:
                return Response({"filters": exc.body()}, status=exc.status)
            return Response(exc.body(), status=exc.status)
        export = exports.request_export(
            user=request.user,
            scope=scope,
            report=data["report"],
            fmt=data["format"],
            filters=normalised,
            tz_name=str(tz),
        )
        return Response(export_payload(export, request), status=status.HTTP_202_ACCEPTED)


class ExportDetailView(ExportBase):
    def get(self, request, export_id):
        pk = as_uuid(export_id)
        export = self.mine().filter(pk=pk).first() if pk else None
        if export is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(export_payload(export, request))


# ── Population insight (MC-041) ──────────────────────────────────────────────


def insight_payload(insight: PopulationInsight) -> dict:
    ready = insight.status == PopulationInsight.STATUS_READY
    return {
        "id": str(insight.pk),
        "day": insight.day,
        "status": insight.status,
        "source": insight.source,
        "content": insight.content,
        "stats": insight.stats if ready else None,
        "model_used": insight.model_used,
        "generated_at": insight.generated_at,
    }


class PopulationInsightView(FeatureGatedView, OrganizationScopedQuerysetMixin, APIView):
    """Today's paragraph for the calling clinician; started on first ask of the
    day (202 while it is written on the ``ai`` worker; inline without one)."""

    feature_key = "population_insight"  # Phase 16 switch

    permission_classes = [IsAuthenticated, IsClinician]

    def get(self, request):
        user = request.user
        if getattr(user, "staff", None) is None:
            return Response({"detail": "Only care-team staff have a population insight."}, status=403)
        today = timezone.localdate()
        mine = self.scope_to_organization(PopulationInsight.objects.filter(user=user))
        insight = mine.filter(day=today).first()
        start = False
        if insight is None:
            try:
                with transaction.atomic():
                    insight = PopulationInsight.objects.create(
                        organization_id=user.organization_id, user=user, day=today
                    )
                start = True
            except IntegrityError:  # a second tab asked at the same moment
                insight = mine.filter(day=today).first()
        elif insight.status == PopulationInsight.STATUS_PENDING and insight.updated_at < timezone.now() - timedelta(
            minutes=settings.MOMCARE_POPULATION_INSIGHT_RETRY_MINUTES
        ):
            insight.save(update_fields=["updated_at"])
            start = True
        if start:
            from momcare_platform.modules.pregnancy.reports.tasks import population_insight_task  # noqa: PLC0415

            target = insight
            enqueue(population_insight_task, str(target.pk), inline=lambda: generate_insight(target))
        ready = insight.status == PopulationInsight.STATUS_READY
        return Response(insight_payload(insight), status=status.HTTP_200_OK if ready else status.HTTP_202_ACCEPTED)
