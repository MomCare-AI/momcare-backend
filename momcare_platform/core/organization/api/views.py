from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.parsers import SafeFormParser, SafeMultiPartParser
from momcare_platform.core.common.permissions import IsHospitalAdmin, IsHospitalStaff
from momcare_platform.core.media.validation import UploadRejected
from momcare_platform.core.organization.api.serializers import (
    AuditLogSerializer,
    OrganizationConfidenceThresholdSerializer,
    OrganizationDeactivationRequestCreateSerializer,
    OrganizationDeactivationRequestSerializer,
    OrganizationSerializer,
)
from momcare_platform.core.organization.models import AuditLog, Organization
from momcare_platform.core.organization.services import (
    DeactivationRequestError,
    request_deactivation,
    store_license_document,
)

NO_HOSPITAL = {"detail": "This account is not attached to a hospital."}


def _locked_organization(org):
    """The hospital row re-read under a lock before an admin's edit.

    The serializer's save writes every column back: an edit that read the row
    before a platform admin's suspension (or an approved deactivation)
    committed wrote ``approved``/active over it, and the hospital kept access.
    """
    return Organization.objects.select_for_update().get(pk=org.pk)


class MyOrganizationView(APIView):
    """The signed-in user's own hospital.

    Scoped by ``request.user.organization`` rather than by a URL id, so there is
    no tenant identifier a caller could tamper with to read another hospital.
    Platform admins have no organization and get 404 here — they work through
    the admin, not a hospital dashboard.

    - ``GET``   — any authenticated member of the hospital.
    - ``PATCH`` — hospital_admin only. Accepts the hospital's ordinary profile
      fields (name, contact, address, timezone, date_format,
      established_date) — see ``OrganizationSerializer`` for exactly which
      fields stay read-only (the review state and the derived/computed
      ones). The confidence threshold is a clinical-safety setting in a
      "narrow on purpose" spirit and gets its own endpoint rather than
      living here — see ``OrganizationConfidenceThresholdView``.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        org = request.user.organization
        # Staff only: an enrolled patient carries her hospital too, and read its
        # licence number, counts and settings (and minted a link to the scan).
        if org is None or not IsHospitalStaff().has_permission(request, self):
            return Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return Response(OrganizationSerializer(org, context={"request": request}).data)

    def patch(self, request):
        org = request.user.organization
        if org is None:
            return Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        if not IsHospitalAdmin().has_permission(request, self):
            return Response(
                {"detail": "Only a hospital administrator can update this."},
                status=status.HTTP_403_FORBIDDEN,
            )

        org = _locked_organization(org)
        serializer = OrganizationSerializer(org, data=request.data, partial=True, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class OrganizationDeactivationRequestView(APIView):
    """A hospital's own request to close its account.

    hospital_admin only, both directions — this is account-closure territory,
    not ordinary profile reading.

    - ``GET``  — the hospital's most recent request (whatever its status), or
      404 if none has ever been made. One call tells the frontend everything
      it needs to render "no request" / "pending review" / "declined,
      see note" without a second endpoint to poll.
    - ``POST`` — make a new one. Refused with 400 while one is already
      pending; the hospital gets a plain answer instead of a duplicate row
      or a raw database error.

    Approving or dismissing a request happens on the platform-admin side —
    Django admin today (``OrganizationDeactivationRequestAdmin``) — never
    from here. This view can only ever create the ask, never resolve it.
    """

    permission_classes = [IsAuthenticated, IsHospitalAdmin]

    def get(self, request):
        org = request.user.organization
        if org is None:
            return Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)

        latest = org.deactivation_requests.order_by("-created_at").first()
        if latest is None:
            return Response(
                {"detail": "No deactivation request has been made for this hospital."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(OrganizationDeactivationRequestSerializer(latest).data)

    def post(self, request):
        org = request.user.organization
        if org is None:
            return Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)

        serializer = OrganizationDeactivationRequestCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            deactivation_request = request_deactivation(
                org,
                by=request.user,
                reason=serializer.validated_data["reason"],
            )
        except DeactivationRequestError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            OrganizationDeactivationRequestSerializer(deactivation_request).data,
            status=status.HTTP_201_CREATED,
        )


class OrganizationConfidenceThresholdView(APIView):
    """Change this hospital's own override of the model confidence threshold.

    Only hospital_admin may change it — the same clinical-safety reasoning
    that keeps every other setting on ``MyOrganizationView`` read-only.
    Sending ``{"confidence_threshold": null}`` clears the override and
    reverts this hospital to following the platform default live — see
    ``Organization.effective_confidence_threshold``.
    """

    permission_classes = [IsAuthenticated, IsHospitalAdmin]

    def patch(self, request):
        org = request.user.organization
        if org is None:
            return Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)

        org = _locked_organization(org)
        serializer = OrganizationConfidenceThresholdSerializer(org, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(OrganizationSerializer(org, context={"request": request}).data)


class OrganizationAuditLogView(APIView):
    """This hospital's own PHI-access trail — who looked at what, when.

    hospital_admin only, same clinical-safety-adjacent restriction as the
    confidence threshold above: this is a compliance record about staff
    conduct, not a general profile detail. Scoped through
    ``request.user.organization`` — the same tamper-proof pattern used
    throughout this file, never a URL id a caller could substitute.

    Read-only, always newest first — an access trail has exactly one
    meaningful order. ``?action=``/``?resource=`` narrow it (e.g. every
    DELETE, or every touch of a specific patient); there is no free-text
    ``?ordering=`` to offer, so this deliberately does not use
    StableOrderingFilter.
    """

    permission_classes = [IsAuthenticated, IsHospitalAdmin]

    def get(self, request):
        org = request.user.organization
        if org is None:
            return Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)

        queryset = AuditLog.objects.filter(user__organization=org).select_related("user")

        action = request.query_params.get("action", "").strip().upper()
        if action:
            queryset = queryset.filter(action=action)
        resource = request.query_params.get("resource", "").strip()
        if resource:
            queryset = queryset.filter(resource__iexact=resource)

        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-timestamp"), request, view=self)
        return paginator.get_paginated_response(AuditLogSerializer(page, many=True).data)


class OrganizationLicenseImageView(APIView):
    """The hospital's licence scan (Phase 9).

    - ``GET``  -- any member of the hospital: whether one is on file, and a
      short-lived signed link to view it (``link`` is null when none is).
    - ``POST`` -- hospital_admin only, multipart ``file``: upload or replace
      it. JPEG, PNG, WebP or PDF, checked by its bytes (Phase 6 media rules).

    Scoped by ``request.user.organization`` -- there is no id in the URL to
    tamper with -- and the document itself sits under media RLS on the same
    hospital. The platform admin views it from the hospital's review page.
    """

    permission_classes = [IsAuthenticated]
    parser_classes = [SafeMultiPartParser, SafeFormParser]

    def get(self, request):
        org = request.user.organization
        # Staff only: an enrolled patient carries her hospital too, and read its
        # licence number, counts and settings (and minted a link to the scan).
        if org is None or not IsHospitalStaff().has_permission(request, self):
            return Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        return Response(license_image_payload(org, request))

    def post(self, request):
        org = request.user.organization
        if org is None:
            return Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        if not IsHospitalAdmin().has_permission(request, self):
            return Response(
                {"detail": "Only a hospital administrator can update this."},
                status=status.HTTP_403_FORBIDDEN,
            )
        uploaded = request.FILES.get("file")
        if uploaded is None:
            return Response({"file": ["Choose a file to upload."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            store_license_document(org, uploaded, by=request.user)
        except UploadRejected as exc:
            return Response({"file": [str(exc)], "code": exc.code}, status=status.HTTP_400_BAD_REQUEST)
        return Response(license_image_payload(org, request), status=status.HTTP_201_CREATED)


def license_image_payload(org, request) -> dict:
    """``{uploaded, uploaded_at, link}`` for a hospital's licence scan; ``link``
    is a fresh signed link (``media/links.py``) or null. Minting a link writes
    an AuditLog row, so who viewed the licence is on record."""
    from momcare_platform.core.media import links  # noqa: PLC0415

    document = org.license_document
    if document is None or not document.has_file:
        return {"uploaded": False, "uploaded_at": None, "link": None}
    return {"uploaded": True, "uploaded_at": document.created_at, "link": links.mint_link(document, request=request)}
