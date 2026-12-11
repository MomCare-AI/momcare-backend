"""Patient transfer endpoints (Phase 11, D24).

Web (``Patient Transfers``), hospital_admin or care_manager:

- ``POST /api/patient-transfers/`` -- the sending hospital asks another to take her on.
- ``GET  /api/patient-transfers/outgoing/`` and ``/incoming/`` (``?status=``).
- ``GET  /api/patient-transfers/{id}/`` -- with its step-by-step history.
- ``POST /api/patient-transfers/{id}/accept/`` (receiver), ``/decline/`` (receiver),
  ``/cancel/`` (sender, while requested).

Web, any hospital staff (location-scoped roles see their own branches):

- ``GET /api/transferred-patients/`` and ``/{id}/`` -- the sender's read-only
  history copy; ``/{id}/readings/`` pages through the frozen readings.

Mobile: ``GET /api/my-hospital/`` -- her current hospital (and where she came
from, after a transfer).

Every transfer query is scoped to the caller's hospital *as one of the two
sides* before the lookup, so a third hospital's id is a 404, never a 403.
"""

from __future__ import annotations

from django.db.models import Q
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsCareManager, IsHospitalAdmin, IsHospitalStaff, IsPatient
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import (
    LocationScopedQuerysetMixin,
    OrganizationScopedQuerysetMixin,
    sees_all_locations_in_org,
    user_location_ids,
)
from momcare_platform.core.patients.models import Patient
from momcare_platform.modules.pregnancy.shared import as_uuid
from momcare_platform.modules.pregnancy.transfers import services
from momcare_platform.modules.pregnancy.transfers.api.serializers import (
    SnapshotReadingSerializer,
    TransferAcceptSerializer,
    TransferCancelSerializer,
    TransferDeclineSerializer,
    TransferredPatientDetailSerializer,
    TransferredPatientListSerializer,
    TransferRequestSerializer,
    transfer_payload,
)
from momcare_platform.modules.pregnancy.transfers.models import (
    PatientTransfer,
    TransferredPatientSnapshot,
    TransferSnapshotItem,
)

NOT_FOUND = {"detail": "Transfer not found."}
PATIENT_NOT_FOUND = {"detail": "Patient not found."}
SNAPSHOT_NOT_FOUND = {"detail": "Transferred patient not found."}
NO_HOSPITAL = {"detail": "This account is not attached to a hospital."}

# A national-ID or MRN clash at the receiver is recorded even though nothing
# moved: "we tried and could not" is part of the transfer's history.
_RECORDED_REFUSALS = {"national_id_conflict", "mrn_conflict"}


def _error(exc: services.TransferError) -> Response:
    body = {"detail": exc.detail}
    if exc.code:
        body["code"] = exc.code
    return Response(body, status=exc.status)


class TransferView(OrganizationScopedQuerysetMixin, APIView):
    """A transfer belongs to two hospitals; each sees it from its own side."""

    permission_classes = [IsAuthenticated, (IsHospitalAdmin | IsCareManager)]

    def transfers(self):
        org_id = self.request.user.organization_id
        if org_id is None:
            return PatientTransfer.objects.none()
        # Both columns, explicitly: the mixin's single-lookup filter cannot say
        # "either side". RLS (the second layer) admits the same two.
        outgoing = Q(from_organization_id=org_id)
        if not sees_all_locations_in_org(self.request.user):
            # A care manager requests transfers only for her branches' patients
            # (the POST below); seeing or cancelling another branch's outgoing
            # transfer went past that reach.
            outgoing &= Q(from_location_id__in=user_location_ids(self.request.user))
        return PatientTransfer.objects.filter(outgoing | Q(to_organization_id=org_id))

    def found(self, transfer_id) -> PatientTransfer | None:
        pk = as_uuid(transfer_id)
        return self.transfers().filter(pk=pk).first() if pk else None

    def page(self, request, queryset):
        state = request.query_params.get("status", "").strip()
        if state:
            queryset = queryset.filter(status=state)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-requested_at", "id"), request, view=self)
        org_id = request.user.organization_id
        return paginator.get_paginated_response([transfer_payload(t, organization_id=org_id) for t in page])


class TransferListCreateView(TransferView):
    def get(self, request):
        """Both directions together (``?direction=`` narrows, like the two lists)."""
        queryset = self.transfers()
        direction = request.query_params.get("direction", "").strip()
        if direction == "outgoing":
            queryset = queryset.filter(from_organization_id=request.user.organization_id)
        elif direction == "incoming":
            queryset = queryset.filter(to_organization_id=request.user.organization_id)
        return self.page(request, queryset)

    def post(self, request):
        if request.user.organization_id is None:
            return Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        serializer = TransferRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        patients = self.scope_to_organization(Patient.objects.all()).filter(
            location__organization_id=request.user.organization_id
        )
        if not sees_all_locations_in_org(request.user):
            patients = patients.filter(location_id__in=user_location_ids(request.user))
        patient = patients.select_related("organization", "location").filter(pk=data["patient"]).first()
        if patient is None:
            return Response(PATIENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            transfer = services.request_transfer(
                patient=patient,
                to_organization_id=data["to_organization"],
                to_location_id=data.get("to_location"),
                reason=data["reason"],
                note=data.get("note", ""),
                by=request.user,
            )
        except services.TransferError as exc:
            return _error(exc)
        return Response(
            transfer_payload(transfer, organization_id=request.user.organization_id, with_events=True),
            status=status.HTTP_201_CREATED,
        )


class OutgoingTransferListView(TransferView):
    def get(self, request):
        return self.page(request, self.transfers().filter(from_organization_id=request.user.organization_id))


class IncomingTransferListView(TransferView):
    def get(self, request):
        return self.page(request, self.transfers().filter(to_organization_id=request.user.organization_id))


class TransferDetailView(TransferView):
    def get(self, request, transfer_id):
        transfer = self.found(transfer_id)
        if transfer is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(transfer_payload(transfer, organization_id=request.user.organization_id, with_events=True))


class TransferAcceptView(TransferView):
    def post(self, request, transfer_id):
        # Scoped to the receiving side first: the sender (or a stranger) gets
        # 404 for "accept", never a 403 that confirms the transfer exists.
        transfer = self.found(transfer_id)
        if transfer is None or transfer.to_organization_id != request.user.organization_id:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = TransferAcceptSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            transfer = services.accept_transfer(
                transfer.pk,
                by=request.user,
                location_id=serializer.validated_data.get("location"),
                mrn=serializer.validated_data.get("mrn"),
            )
        except services.TransferError as exc:
            if exc.code in _RECORDED_REFUSALS:
                services.record_blocked_accept(transfer.pk, by=request.user, detail=exc.detail)
            return _error(exc)
        return Response(transfer_payload(transfer, organization_id=request.user.organization_id, with_events=True))


class TransferDeclineView(TransferView):
    def post(self, request, transfer_id):
        transfer = self.found(transfer_id)
        if transfer is None or transfer.to_organization_id != request.user.organization_id:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = TransferDeclineSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            transfer = services.decline_transfer(
                transfer.pk, by=request.user, reason=serializer.validated_data["reason"]
            )
        except services.TransferError as exc:
            return _error(exc)
        return Response(transfer_payload(transfer, organization_id=request.user.organization_id, with_events=True))


class TransferCancelView(TransferView):
    def post(self, request, transfer_id):
        transfer = self.found(transfer_id)
        if transfer is None or transfer.from_organization_id != request.user.organization_id:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = TransferCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            transfer = services.cancel_transfer(
                transfer.pk, by=request.user, reason=serializer.validated_data.get("reason", "")
            )
        except services.TransferError as exc:
            return _error(exc)
        return Response(transfer_payload(transfer, organization_id=request.user.organization_id, with_events=True))


# ── The sender's read-only history ───────────────────────────────────────────


class TransferredPatientView(LocationScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "organization"
    location_lookup = "from_location"

    def snapshots(self):
        queryset = TransferredPatientSnapshot.objects.all()
        if self.request.user.organization_id is None:
            return queryset.none()
        return self.scope_to_locations(queryset)

    def found(self, snapshot_id) -> TransferredPatientSnapshot | None:
        pk = as_uuid(snapshot_id)
        return self.snapshots().filter(pk=pk).first() if pk else None


class TransferredPatientListView(TransferredPatientView):
    def get(self, request):
        queryset = self.snapshots()
        search = request.query_params.get("search", "").strip()
        if search:
            queryset = queryset.filter(patient_name__icontains=search)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-transferred_at", "id"), request, view=self)
        return paginator.get_paginated_response(TransferredPatientListSerializer(page, many=True).data)


class TransferredPatientDetailView(TransferredPatientView):
    def get(self, request, snapshot_id):
        snapshot = self.found(snapshot_id)
        if snapshot is None:
            return Response(SNAPSHOT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(TransferredPatientDetailSerializer(snapshot).data)


class TransferredPatientReadingsView(TransferredPatientView):
    def get(self, request, snapshot_id):
        snapshot = self.found(snapshot_id)
        if snapshot is None:
            return Response(SNAPSHOT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        queryset = TransferSnapshotItem.objects.filter(
            snapshot=snapshot, organization_id=snapshot.organization_id, kind=TransferSnapshotItem.KIND_READING
        ).order_by("-occurred_at", "id")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(SnapshotReadingSerializer(page, many=True).data)


# ── Her app ──────────────────────────────────────────────────────────────────


class MyHospitalView(APIView):
    """Her current hospital and branch, and where she came from after a transfer.

    Her own rows only, under the bypass with an explicit filter on her account
    (the ``PatientSelfView`` pattern): before enrolment she has no hospital and
    no RLS context, and right after a transfer her access token may still
    carry the old one until it refreshes -- this answer is right either way.
    """

    permission_classes = [IsAuthenticated, IsPatient]

    def get(self, request):
        with bypass_rls():
            patient = Patient.objects.filter(user=request.user).select_related("organization", "location").first()
            if patient is None:
                return Response({"enrolled": False, "hospital": None, "location": None, "transferred_from": None})
            last = (
                PatientTransfer.objects.filter(patient=patient, status=PatientTransfer.STATUS_COMPLETED)
                .order_by("-completed_at")
                .first()
            )
            org, location = patient.organization, patient.location
            body = {
                "enrolled": True,
                "hospital": {
                    "id": str(org.id),
                    "name": org.name,
                    "phone": org.phone,
                    "email": org.email,
                    "city": org.city,
                    "country": org.country,
                },
                "location": {
                    "id": str(location.id),
                    "name": location.name,
                    "phone": location.phone,
                    "address_line1": location.address_line1,
                    "city": location.city,
                },
                "transferred_from": (
                    {"hospital_name": last.from_organization_name, "transferred_at": last.completed_at}
                    if last is not None
                    else None
                ),
            }
        return Response(body)
