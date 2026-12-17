"""Printout endpoints (Phase 18, design C9). Feature key ``printouts``.

Web (any hospital staff role; scoped to the caller's hospital before every
lookup, so another hospital's pregnancy or printout is a 404):
``POST /api/pregnancies/{id}/printouts/`` (202, built inline without a broker)
and ``GET /api/printouts/{id}/`` (status, then the signed download link).

Mobile (hers): ``GET|POST /api/my-printouts/`` and ``GET /api/my-printouts/{id}/``
-- her antenatal card any time, her discharge summary once discharged; she
sees only the printouts she asked for.

The file leaves only through the 5-minute signed link, minted (and audited)
after the scope check found the printout, while the file exists.
"""

from __future__ import annotations

from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.response import Response

from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.media import links
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.reports import printouts
from momcare_platform.modules.pregnancy.reports.models import PatientPrintout
from momcare_platform.modules.pregnancy.shared import (
    ENROLMENT_REQUIRED,
    PREGNANCY_NOT_FOUND,
    HerView,
    StaffScopedView,
    as_uuid,
)
from momcare_platform.modules.pregnancy.visits.api.serializers import StrictSerializer

FEATURE = "printouts"
NOT_FOUND = {"detail": "Printout not found."}


class PrintoutRequestSerializer(StrictSerializer):
    kind = serializers.ChoiceField(choices=PatientPrintout.KIND_CHOICES)


class MyPrintoutRequestSerializer(PrintoutRequestSerializer):
    # Her own record: which pregnancy (default: her open episode, else her latest).
    pregnancy = serializers.UUIDField(required=False)


def printout_payload(printout: PatientPrintout, request) -> dict:
    asset = printout.asset
    # Review batch 61: past its expiry it is "expired" even before cleanup_media
    # removes the bytes (the link minted then answered 404), as batch 55 did for
    # report exports.
    available = (
        printout.status == PatientPrintout.STATUS_READY
        and asset is not None
        and asset.has_file
        and (asset.expires_at is None or asset.expires_at > timezone.now())
    )
    expired = printout.status == PatientPrintout.STATUS_READY and not available
    file = asset if available else None
    return {
        "id": str(printout.pk),
        "kind": printout.kind,
        "pregnancy_id": str(printout.pregnancy_id),
        "status": "expired" if expired else printout.status,
        "error": printout.error,
        "created_at": printout.created_at,
        "finished_at": printout.finished_at,
        "expires_at": file.expires_at if file else None,
        "filename": file.original_filename if file else "",
        "download": links.mint_link(file, request=request) if file else None,
        "language": "en",
    }


def _refused(exc: printouts.PrintoutError) -> Response:
    return Response({"detail": str(exc), "code": exc.code}, status=exc.status)


class PrintoutStaffView(FeatureGatedView, StaffScopedView):
    feature_key = FEATURE
    organization_lookup = "organization"


class PregnancyPrintoutCreateView(PrintoutStaffView):
    def post(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = PrintoutRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        kind = serializer.validated_data["kind"]
        try:
            printouts.check_allowed(kind, pregnancy, for_her=False)
        except printouts.PrintoutError as exc:
            return _refused(exc)
        printout = printouts.request_printout(pregnancy=pregnancy, kind=kind, by=request.user)
        printout = self.scope_to_organization(PatientPrintout.objects.select_related("asset")).get(pk=printout.pk)
        return Response(printout_payload(printout, request), status=status.HTTP_202_ACCEPTED)


class PrintoutDetailView(PrintoutStaffView):
    def get(self, request, printout_id):
        pk = as_uuid(printout_id)
        printout = (
            self.scope_to_organization(PatientPrintout.objects.select_related("asset")).filter(pk=pk).first()
            if pk
            else None
        )
        if printout is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(printout_payload(printout, request))


class MyPrintoutBase(FeatureGatedView, HerView):
    feature_key = FEATURE

    def mine(self):
        # Hers at her hospital, and only those she asked for herself.
        return self.her_rows(PatientPrintout.objects.select_related("asset")).filter(requested_by=self.request.user)


class MyPrintoutListCreateView(MyPrintoutBase):
    def get(self, request):
        if request.user.organization_id is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(self.mine().order_by("-created_at", "id"), request, view=self)
        return paginator.get_paginated_response([printout_payload(p, request) for p in page])

    def post(self, request):
        if request.user.organization_id is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = MyPrintoutRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        hers = self.her_rows(Pregnancy.objects.select_related("patient"), lookup="patient__organization")
        if data.get("pregnancy"):
            pregnancy = hers.filter(pk=data["pregnancy"]).first()
        else:
            pregnancy = hers.filter(status=Pregnancy.STATUS_ACTIVE).first() or hers.order_by("-created_at").first()
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            printouts.check_allowed(data["kind"], pregnancy, for_her=True)
        except printouts.PrintoutError as exc:
            return _refused(exc)
        printout = printouts.request_printout(pregnancy=pregnancy, kind=data["kind"], by=request.user)
        printout = self.mine().get(pk=printout.pk)
        return Response(printout_payload(printout, request), status=status.HTTP_202_ACCEPTED)


class MyPrintoutDetailView(MyPrintoutBase):
    def get(self, request, printout_id):
        pk = as_uuid(printout_id)
        printout = self.mine().filter(pk=pk).first() if pk else None
        if printout is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(printout_payload(printout, request))
