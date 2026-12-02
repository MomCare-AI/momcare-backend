"""Cuff calibration checks (hospital) and the approved-model list (platform
admin) -- Phase 15.

Hospital side: a clinician records a cuff measurement taken beside the band;
the server pairs it with the band's window. Everything is scoped to the
caller's hospital before any lookup (another hospital's check or band is 404),
and the band is looked up through ``devices.hospital_devices`` -- the same
three clauses as the band table's RLS policy.

Platform side: the per-model report across every hospital (aggregate
statistics only) and the validations that put a model on the approved list.
These views run in ``bypass_rls()`` like every console view.
"""

from __future__ import annotations

import uuid

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsClinician, IsHospitalAdmin
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin
from momcare_platform.core.platform_admin.api.console_views import PlatformConsoleView
from momcare_platform.modules.pregnancy.vitals import approvals, calibration
from momcare_platform.modules.pregnancy.vitals import devices as device_services
from momcare_platform.modules.pregnancy.vitals.api.calibration_serializers import (
    CalibrationCheckCreateSerializer,
    CalibrationCheckSerializer,
    DeviceModelValidationCreateSerializer,
    DeviceModelValidationSerializer,
    RevokeValidationSerializer,
    VoidSerializer,
)
from momcare_platform.modules.pregnancy.vitals.models import (
    Device,
    DeviceCalibrationCheck,
    DeviceModel,
    DeviceModelValidation,
    VitalReading,
)

CHECK_NOT_FOUND = {"detail": "Calibration check not found."}
MODEL_NOT_FOUND = {"detail": "Device model not found."}


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _bad_filters(params) -> Response | None:
    for name in ("model", "device"):
        value = (params.get(name) or "").strip()
        if value and not _is_uuid(value):
            return Response({name: "Must be an id."}, status=status.HTTP_400_BAD_REQUEST)
    return None


class CalibrationBase(OrganizationScopedQuerysetMixin, APIView):
    """Clinicians record; clinicians and the hospital admin read."""

    organization_lookup = "organization"

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), (IsClinician | IsHospitalAdmin)()]  # type: ignore[operator]
        return [IsAuthenticated(), IsClinician()]

    def checks(self):
        return self.scope_to_organization(DeviceCalibrationCheck.objects.all())

    def readings(self):
        return VitalReading.objects.filter(
            pregnancy__patient__location__organization_id=self.request.user.organization_id
        ).select_related("pregnancy")

    def get_check(self, check_id):
        try:
            return self.checks().get(pk=check_id)
        except DeviceCalibrationCheck.DoesNotExist, DjangoValidationError, ValueError:
            return None

    @staticmethod
    def listed(queryset):
        # Prefetch, never join: the band, model, patient or author may be
        # unreadable by this hospital later (an NGO band returned, a transfer).
        return queryset.prefetch_related("device", "device_model", "patient", "recorded_by")


class CalibrationCheckListView(CalibrationBase):
    """GET/POST /api/device-calibration-checks/."""

    def get(self, request):
        error = _bad_filters(request.query_params)
        if error:
            return error
        checks, _ = calibration.filter_checks(self.checks(), request.query_params)
        match_status = request.query_params.get("match_status")
        if match_status:
            checks = checks.filter(match_status=match_status)
        if request.query_params.get("include_voided", "").lower() not in ("1", "true", "yes"):
            checks = checks.filter(voided_at__isnull=True)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(self.listed(checks.order_by("-measured_at", "-id")), request, view=self)
        return paginator.get_paginated_response(CalibrationCheckSerializer(page, many=True).data)

    def post(self, request):
        serializer = CalibrationCheckCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        device = (
            device_services.hospital_devices(Device.objects.all(), request.user.organization_id)
            .select_related("model")
            .filter(pk=data["device"])
            .first()
        )
        if device is None:
            return Response({"device": "Device not found."}, status=status.HTTP_404_NOT_FOUND)
        try:
            check = calibration.record_check(
                organization_id=request.user.organization_id,
                device=device,
                data=data,
                readings=self.readings(),
                recorded_by=request.user,
            )
        except calibration.CalibrationError as exc:
            return Response({"detail": exc.detail, "code": exc.code}, status=exc.status)
        return Response(CalibrationCheckSerializer(check).data, status=status.HTTP_201_CREATED)


class CalibrationCheckDetailView(CalibrationBase):
    """GET /api/device-calibration-checks/<id>/."""

    def get(self, request, check_id):
        check = self.get_check(check_id)
        if check is None:
            return Response(CHECK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(CalibrationCheckSerializer(check).data)


class CalibrationCheckMatchView(CalibrationBase):
    """POST /api/device-calibration-checks/<id>/match/ -- look for the window again."""

    def post(self, request, check_id):
        check = self.get_check(check_id)
        if check is None:
            return Response(CHECK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            check = calibration.rematch(check, self.readings())
        except calibration.CalibrationError as exc:
            return Response({"detail": exc.detail, "code": exc.code}, status=exc.status)
        return Response(CalibrationCheckSerializer(check).data)


class CalibrationCheckVoidView(CalibrationBase):
    """POST /api/device-calibration-checks/<id>/void/ -- drop a wrong check from every report."""

    def post(self, request, check_id):
        check = self.get_check(check_id)
        if check is None:
            return Response(CHECK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = VoidSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            check = calibration.void_check(check, by=request.user, reason=serializer.validated_data["reason"])
        except calibration.CalibrationError as exc:
            return Response({"detail": exc.detail, "code": exc.code}, status=exc.status)
        return Response(CalibrationCheckSerializer(check).data)


class CalibrationReportView(CalibrationBase):
    """GET /api/device-calibration-checks/report/?model=&firmware=&device= --
    this hospital's own checks only."""

    def get(self, request):
        error = _bad_filters(request.query_params)
        if error:
            return error
        checks, applied = calibration.filter_checks(self.checks(), request.query_params)
        return Response({"scope": "hospital", "filters": applied, **calibration.report(checks)})


# ── the platform admin ──────────────────────────────────────────────────────


class _ModelConsoleView(PlatformConsoleView):
    def get_model(self, model_id):
        try:
            return DeviceModel.objects.get(pk=model_id)
        except DeviceModel.DoesNotExist, DjangoValidationError, ValueError:
            return None


class PlatformCalibrationReportView(_ModelConsoleView):
    """GET /api/platform-admin/device-models/<id>/calibration-report/?firmware=

    Across every hospital: statistics and counts only, never a check, a
    patient or a hospital id. Without ``firmware`` every version is pooled
    (and the response says so): a validation is always per firmware."""

    def get(self, request, model_id):
        model = self.get_model(model_id)
        if model is None:
            return Response(MODEL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        firmware = request.query_params.get("firmware") if "firmware" in request.query_params else None
        if firmware is not None:
            firmware = firmware.strip()
        firmware_seen = list(
            DeviceCalibrationCheck.objects.filter(device_model=model, voided_at__isnull=True)
            .values("firmware")
            .annotate(checks=Count("id"))
            .order_by("firmware")
        )
        return Response(
            {
                "scope": "platform",
                "device_model": {"id": str(model.pk), "name": str(model)},
                "firmware": firmware,
                "firmware_pooled": firmware is None,
                "firmware_seen": firmware_seen,
                **approvals.platform_report(model, firmware),
            }
        )


class PlatformDeviceModelValidationListView(_ModelConsoleView):
    """GET/POST /api/platform-admin/device-models/<id>/validations/."""

    def get(self, request, model_id):
        model = self.get_model(model_id)
        if model is None:
            return Response(MODEL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        validations = DeviceModelValidation.objects.filter(device_model=model).prefetch_related(
            "validated_by", "revoked_by"
        )
        return self.paginate(validations.order_by("-validated_at", "-id"), DeviceModelValidationSerializer)

    def post(self, request, model_id):
        model = self.get_model(model_id)
        if model is None:
            return Response(MODEL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = DeviceModelValidationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            validation = approvals.grant(
                model,
                firmware_version=data["firmware_version"].strip(),
                evidence_kind=data["evidence_kind"],
                evidence_reference=data["evidence_reference"],
                vitals_covered=data["vitals_covered"],
                note=data["note"],
                by=request.user,
                request=request,
            )
        except approvals.ApprovalRefused as exc:
            body: dict = {"detail": exc.detail, "code": exc.code}
            if exc.report is not None:
                body["report"] = exc.report
            return Response(body, status=exc.status)
        return Response(DeviceModelValidationSerializer(validation).data, status=status.HTTP_201_CREATED)


class PlatformDeviceModelValidationRevokeView(_ModelConsoleView):
    """POST /api/platform-admin/device-models/<id>/validations/<vid>/revoke/."""

    def post(self, request, model_id, validation_id):
        try:
            validation = DeviceModelValidation.objects.get(pk=validation_id, device_model_id=model_id)
        except DeviceModelValidation.DoesNotExist, DjangoValidationError, ValueError:
            return Response({"detail": "Validation not found."}, status=status.HTTP_404_NOT_FOUND)
        serializer = RevokeValidationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            validation = approvals.revoke(
                validation, reason=serializer.validated_data["reason"], by=request.user, request=request
            )
        except approvals.ApprovalRefused as exc:
            return Response({"detail": exc.detail, "code": exc.code}, status=exc.status)
        return Response(DeviceModelValidationSerializer(validation).data)
