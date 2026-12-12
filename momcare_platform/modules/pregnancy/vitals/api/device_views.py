"""Band endpoints (Phase 5): her app's ``/api/my-device/``, the hospital's
device detail/status/coverage, and the platform's band-model catalogue.

Her side resolves everything through HER active pregnancy at HER hospital, so
there is no id in her URLs to probe with: she can only ever reach the band on
her own wrist. The hospital side is scoped to the caller's hospital before any
lookup, so another hospital's band is "not found".
"""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle, UserRateThrottle
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsHospitalStaff, IsPatient
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin
from momcare_platform.core.common.sync import read_json_body
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.core.platform_admin.api.console_views import PlatformConsoleView
from momcare_platform.modules.pregnancy.vitals import approvals, ingestion
from momcare_platform.modules.pregnancy.vitals import devices as device_services
from momcare_platform.modules.pregnancy.vitals.api.serializers import (
    DeviceEventSerializer,
    DeviceModelBriefSerializer,
    DeviceModelSerializer,
    DeviceNoticeSerializer,
    DeviceSerializer,
    DeviceStatusPingSerializer,
    DeviceStatusSerializer,
    DeviceUpdateSerializer,
    MyDeviceSerializer,
    PairDeviceSerializer,
)
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceModel
from momcare_platform.modules.pregnancy.vitals.services import MonitoringError

ENROLMENT_REQUIRED = {
    "detail": "Your hospital needs to enrol your pregnancy before a band can send readings.",
    "code": "enrolment_required",
}
NO_PAIRED_BAND = {"detail": "You have no paired band. Pair one first.", "code": "no_paired_band"}
DEVICE_NOT_FOUND = {"detail": "Device not found."}


class DeviceUploadThrottle(SimpleRateThrottle):
    """Per band: her paired band's id (she has at most one), so a phone stuck
    in a retry loop cannot flood the scorer. The phone sends one window per
    five minutes, or a batch of 12 an hour; the default leaves room for an
    offline backlog to drain at 12 windows a request."""

    scope = "device_upload"

    def get_cache_key(self, request, view):
        device_id = (
            Device.objects.filter(
                assigned_pregnancy__patient__user=request.user,
                status=Device.STATUS_ASSIGNED,
            )
            .values_list("id", flat=True)
            .first()
        )
        ident = device_id or f"user-{request.user.pk}"
        return self.cache_format % {"scope": self.scope, "ident": ident}


class DeviceStatusThrottle(DeviceUploadThrottle):
    scope = "device_status"


# ── her app ─────────────────────────────────────────────────────────────────


class MyDeviceBase(OrganizationScopedQuerysetMixin, APIView):
    """Patients only; every lookup goes through her own active pregnancy."""

    permission_classes = [IsAuthenticated, IsPatient]
    organization_lookup = "patient__location__organization"

    def pregnancy(self):
        return device_services.active_pregnancy_for(
            self.request.user,
            queryset=self.scope_to_organization(Pregnancy.objects.all()),
        )

    def body(self, device, pregnancy):
        return {
            "enrolled": pregnancy is not None,
            "pregnancy_id": str(pregnancy.pk) if pregnancy else None,
            "device": MyDeviceSerializer(device).data if device else None,
            "warning": device_services.unverified_warning(device),
            "notices": DeviceNoticeSerializer(device_services.open_notices(device, pregnancy), many=True).data,
        }


class MyDeviceView(MyDeviceBase):
    """GET /api/my-device/ -- her band, its status and her open notices."""

    def get(self, request):
        pregnancy = self.pregnancy()
        device = device_services.device_for_pregnancy(pregnancy) if pregnancy else None
        return Response(self.body(device, pregnancy))


class MyDevicePairView(MyDeviceBase):
    """POST /api/my-device/pair/ -- claim a band by its serial number."""

    def post(self, request):
        pregnancy = self.pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = PairDeviceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            device = device_services.pair_device(
                pregnancy=pregnancy,
                serial_number=serializer.validated_data["serial_number"],
                actor=request.user,
                versions=serializer.versions(),
            )
        except LookupError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_404_NOT_FOUND)
        except MonitoringError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(self.body(device, pregnancy))


class MyDeviceUnpairView(MyDeviceBase):
    """POST /api/my-device/unpair/ -- release her band."""

    def post(self, request):
        pregnancy = self.pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        device = device_services.device_for_pregnancy(pregnancy)
        if device is None:
            return Response(NO_PAIRED_BAND, status=status.HTTP_404_NOT_FOUND)
        device_services.unpair_device(device=device, actor=request.user)
        return Response(self.body(None, pregnancy))


class _PairedDeviceMixin:
    """Her paired band: enrolled, a band on her pregnancy, and claimed by her app."""

    def paired(self, request):
        pregnancy = self.pregnancy()  # type: ignore[attr-defined]
        if pregnancy is None:
            return None, None, Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        device = device_services.device_for_pregnancy(pregnancy)
        if device is None or device.paired_at is None:
            return pregnancy, None, Response(NO_PAIRED_BAND, status=status.HTTP_404_NOT_FOUND)
        return pregnancy, device, None


class MyDeviceStatusView(_PairedDeviceMixin, MyDeviceBase):
    """POST /api/my-device/status/ -- battery, firmware, connected."""

    throttle_classes = [UserRateThrottle, DeviceStatusThrottle]

    def post(self, request):
        pregnancy, device, error = self.paired(request)
        if error:
            return error
        serializer = DeviceStatusPingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        device = device_services.record_status(
            device=device,
            battery_pct=data["battery_pct"],
            connected=data.get("connected"),
            versions=serializer.versions(),
            actor=request.user,
        )
        return Response(self.body(device, pregnancy))


def _read_body(request) -> tuple[object | None, Response | None]:
    """The JSON body, gunzipped when ``Content-Encoding: gzip``, capped at
    ``MAX_BODY_BYTES`` *after* decompression (a small gzip can expand to
    gigabytes); NaN/Infinity refused. Since Phase 16 the reader is the shared
    sync helper's (``core/common/sync.py``), unchanged."""
    return read_json_body(request, max_bytes=ingestion.MAX_BODY_BYTES)


class MyDeviceWindowsView(_PairedDeviceMixin, MyDeviceBase):
    """POST /api/my-device/windows/ -- up to 12 five-minute windows from her band.

    Band data forwarded by her phone (D4). Nothing in the body names a
    patient, pregnancy or device: all three are hers by construction.
    """

    throttle_classes = [UserRateThrottle, DeviceUploadThrottle]

    def post(self, request):
        pregnancy, device, error = self.paired(request)
        if error:
            return error
        data, error = _read_body(request)
        if error:
            return error
        try:
            windows = ingestion.parse_batch(data)
            versions = ingestion.parse_device_info(data)
        except ingestion.WindowPayloadError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if versions:
            # Phase 15: before the windows, so each stored reading names the
            # firmware the band reports now and is flagged against it.
            with transaction.atomic():
                device_services.record_versions(device, versions, actor=request.user)
        results = ingestion.ingest_windows(device, windows)
        created = sum(1 for r in results if r["status"] == "created")
        body = {
            "device_id": str(device.pk),
            "unverified_device": not device.is_verified,
            "unverified_reason": device.unverified_reason,
            "firmware": device.firmware,
            "created": created,
            "duplicates": sum(1 for r in results if r["status"] == "duplicate"),
            "rejected": sum(1 for r in results if r["status"] == "rejected"),
            "results": results,
        }
        return Response(body, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


# ── the hospital ────────────────────────────────────────────────────────────


class StaffDeviceBase(OrganizationScopedQuerysetMixin, APIView):
    """Any hospital staff role, like the existing device list (Neuro_RPM's
    DeviceViewSet). Scoped to the caller's hospital before the lookup."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "organization"

    def get_device(self, device_id):
        try:
            return (
                # Scoped before the lookup: its own bands, plus NGO bands lent
                # to it or worn by its patients (Phase 10A).
                device_services.hospital_devices(Device.objects.all(), self.request.user.organization_id)
                .select_related("model", "assigned_pregnancy__patient__location")
                .get(pk=device_id)
            )
        except Device.DoesNotExist, DjangoValidationError, ValueError:
            return None


class DeviceDetailView(StaffDeviceBase):
    """GET/PATCH /api/devices/<id>/ -- one band, with its recent history."""

    def get(self, request, device_id):
        device = self.get_device(device_id)
        if device is None:
            return Response(DEVICE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = DeviceSerializer(device).data
        body["recent_events"] = DeviceEventSerializer(
            # This hospital's rows only: an NGO band lent here after another
            # hospital's patient wore it carries that hospital's history (her
            # name as the pairing's actor). RLS refuses them too; this does not
            # rely on it.
            device.events.filter(organization_id=request.user.organization_id)
            .select_related("actor")
            .order_by("-created_at")[:20],
            many=True,
        ).data
        return Response(body)

    def patch(self, request, device_id):
        device = self.get_device(device_id)
        if device is None:
            return Response(DEVICE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if device.owner_ngo_id is not None:
            # The NGO's band: its model (which decides whether readings are
            # flagged unverified) and notes are the NGO's record, not the
            # borrowing hospital's. Status changes are refused the same way.
            return Response(
                {"detail": "This band belongs to an NGO: only the NGO edits its record.", "code": "ngo_band"},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = DeviceUpdateSerializer(device, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        device.refresh_from_db()
        return Response(DeviceSerializer(device).data)


class DeviceStatusView(StaffDeviceBase):
    """POST /api/devices/<id>/status/ -- mark faulty, lost, returned or in stock."""

    def post(self, request, device_id):
        device = self.get_device(device_id)
        if device is None:
            return Response(DEVICE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = DeviceStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            device = device_services.set_device_status(
                device=device,
                status=serializer.validated_data["status"],
                reason=serializer.validated_data["reason"],
                actor=request.user,
            )
        except MonitoringError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(DeviceSerializer(device).data)


class DeviceCoverageView(StaffDeviceBase):
    """GET /api/devices/<id>/coverage/?months=6 -- days per month with data."""

    def get(self, request, device_id):
        device = self.get_device(device_id)
        if device is None:
            return Response(DEVICE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        raw = request.query_params.get("months", "6")
        if not (raw.isascii() and raw.isdigit()) or not 1 <= int(raw) <= 24:
            return Response({"months": "Must be a whole number from 1 to 24."}, status=status.HTTP_400_BAD_REQUEST)
        tz = device_services.device_timezone(device)
        return Response(
            {
                "device_id": str(device.pk),
                "timezone": str(tz),
                "months": device_services.coverage_by_month(
                    device, months=int(raw), tzinfo=tz, organization_id=request.user.organization_id
                ),
            },
        )


class DeviceModelCatalogueView(APIView):
    """GET /api/device-models/ -- the active catalogue, for the hospital's
    "register a band" picker. Platform reference data: no tenant filter."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def get(self, request):
        models = DeviceModel.objects.filter(is_active=True).order_by("manufacturer", "model_name")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(models, request, view=self)
        return paginator.get_paginated_response(DeviceModelBriefSerializer(page, many=True).data)


# ── the platform admin ──────────────────────────────────────────────────────


def _catalogue():
    """The catalogue with the console's counts. ``distinct``: two to-many
    joins in one query would otherwise multiply each other."""
    return DeviceModel.objects.annotate(
        device_count=Count("devices", distinct=True),
        active_validations=Count("validations", filter=Q(validations__revoked_at__isnull=True), distinct=True),
    )


class PlatformDeviceModelListView(PlatformConsoleView):
    """GET/POST /api/platform-admin/device-models/."""

    def get(self, request):
        models = _catalogue().order_by("manufacturer", "model_name")
        is_active = request.query_params.get("is_active")
        if is_active is not None and is_active != "":
            models = models.filter(is_active=is_active.lower() in ("1", "true", "yes"))
        search = (request.query_params.get("search") or "").strip()
        if search:
            models = models.filter(Q(manufacturer__icontains=search) | Q(model_name__icontains=search))
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(models, request, view=self)
        return paginator.get_paginated_response(DeviceModelSerializer(page, many=True).data)

    def post(self, request):
        serializer = DeviceModelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        model = serializer.save()
        approvals.record_catalogue_change(model, "create", by=request.user, request=request)
        return Response(DeviceModelSerializer(_catalogue().get(pk=model.pk)).data, status=status.HTTP_201_CREATED)


class PlatformDeviceModelDetailView(PlatformConsoleView):
    """GET/PATCH/DELETE /api/platform-admin/device-models/<id>/."""

    def get_model(self, model_id):
        try:
            return _catalogue().get(pk=model_id)
        except DeviceModel.DoesNotExist, DjangoValidationError, ValueError:
            return None

    def get(self, request, model_id):
        model = self.get_model(model_id)
        if model is None:
            return Response({"detail": "Device model not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(DeviceModelSerializer(model).data)

    def patch(self, request, model_id):
        model = self.get_model(model_id)
        if model is None:
            return Response({"detail": "Device model not found."}, status=status.HTTP_404_NOT_FOUND)
        serializer = DeviceModelSerializer(model, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        approvals.record_catalogue_change(
            model, "update", by=request.user, request=request, metadata={"fields": sorted(serializer.validated_data)}
        )
        return Response(DeviceModelSerializer(self.get_model(model_id)).data)

    def delete(self, request, model_id):
        """Removes an entry nobody uses. One that bands point at stays, so
        their history keeps its meaning: retire it with is_active=false."""
        model = self.get_model(model_id)
        if model is None:
            return Response({"detail": "Device model not found."}, status=status.HTTP_404_NOT_FOUND)
        label = DeviceModel(pk=model.pk, manufacturer=model.manufacturer, model_name=model.model_name)
        try:
            with transaction.atomic():
                model.delete()
        except ProtectedError:
            return Response(
                {"detail": "Bands are registered with this model. Set is_active to false to retire it instead."},
                status=status.HTTP_409_CONFLICT,
            )
        approvals.record_catalogue_change(label, "delete", by=request.user, request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)
