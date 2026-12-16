"""Document and extraction endpoints (Phase 6).

Web (hospital staff), all scoped to the caller's hospital before any lookup --
another hospital's document or job is 404, never 403:

- ``GET|POST /api/documents/`` -- a patient's stored documents; upload one
  (needs her ``document_storage`` consent, D22).
- ``GET|DELETE /api/documents/{id}/`` and ``GET /api/documents/{id}/file-link/``.
- ``POST /api/document-extractions/`` -- upload an ID card or a previous
  pregnancy record to pre-fill the onboarding form: **202** + the job; and
  ``GET /api/document-extractions/{id}/`` to poll it.

Mobile (her own; ``PatientSelfView`` pattern -- under ``bypass_rls()`` and
filtered on her own account, because her pre-hospital upload has no hospital):

- ``POST /api/my-profile/extractions/`` -- her ID card, to pre-fill her profile.
- ``GET /api/my-profile/extractions/{id}/``.

The lab-report flows (her upload from home, the review queue) live in
``modules/pregnancy/labs``.
"""

from __future__ import annotations

import functools
import uuid

from django.apps import apps
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.parsers import SafeFormParser, SafeMultiPartParser
from momcare_platform.core.common.permissions import IsHospitalStaff, IsPatient
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin
from momcare_platform.core.media import links, services
from momcare_platform.core.media.api.serializers import (
    DocumentExtractionSerializer,
    MediaAssetSerializer,
    PatientDocumentUploadSerializer,
    PrefillExtractionSerializer,
    UploadSerializer,
)
from momcare_platform.core.media.models import DocumentExtraction, MediaAsset
from momcare_platform.core.media.validation import UploadRejected
from momcare_platform.core.patients.consents import has_consent
from momcare_platform.core.patients.models import CONSENT_DOCUMENT_STORAGE, Patient

NOT_FOUND = {"detail": "Document not found."}
JOB_NOT_FOUND = {"detail": "Extraction not found."}
CONSENT_REQUIRED = {
    "detail": "She has not agreed to her documents being stored. Record her document-storage consent first.",
    "code": "consent_required",
    "consent_purpose": CONSENT_DOCUMENT_STORAGE,
}


class DocumentUploadThrottle(UserRateThrottle):
    """Per user, uploads only (``DJANGO_THROTTLE_DOCUMENT_UPLOAD``, 60/hour):
    reading a list on the same view is not counted."""

    scope = "document_upload"

    def allow_request(self, request, view):
        if request.method != "POST":
            return True
        return super().allow_request(request, view)


UPLOAD_THROTTLES = [*api_settings.DEFAULT_THROTTLE_CLASSES, DocumentUploadThrottle]


def as_uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError, TypeError, AttributeError:
        return None


def rejected(exc: UploadRejected) -> Response:
    return Response({"file": [str(exc)], "code": exc.code}, status=status.HTTP_400_BAD_REQUEST)


def accepted(extraction: DocumentExtraction, **extra) -> Response:
    body = {"extraction": DocumentExtractionSerializer(extraction).data, **extra}
    return Response(body, status=status.HTTP_202_ACCEPTED)


class StaffMediaView(OrganizationScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "organization"

    def assets(self):
        return self.scope_to_organization(MediaAsset.objects.filter(is_deleted=False)).select_related(
            "uploaded_by", "patient"
        )

    def record_documents(self):
        """Documents on a record. An unattached pre-fill upload is reached
        through its extraction, not listed as a patient document. Review batch
        41: a meal photo she has not confirmed carries her patient while still
        unattached, so ``patient`` alone listed it -- staff could open and
        delete a photo she may never keep (and that may never be stored at all
        without her document consent)."""
        return (
            self.assets()
            .filter(patient__isnull=False)
            .exclude(purpose=MediaAsset.PURPOSE_PREFILL, attached_at__isnull=True)
        )

    def get_asset(self, asset_id):
        pk = as_uuid(asset_id)
        if pk is None:
            return None
        return self.record_documents().filter(pk=pk).first()

    def get_patient(self, patient_id):
        pk = as_uuid(patient_id)
        if pk is None:
            return None
        patients = Patient.objects.all()
        user = self.request.user
        if user.organization_id is None:
            return None
        return (
            patients.filter(pk=pk, location__organization_id=user.organization_id).select_related("location").first()
        )


class DocumentListCreateView(StaffMediaView):
    parser_classes = [SafeMultiPartParser, SafeFormParser]
    throttle_classes = UPLOAD_THROTTLES

    def get(self, request):
        queryset = self.record_documents()
        patient = request.query_params.get("patient")
        if patient:
            pk = as_uuid(patient)
            queryset = queryset.filter(patient_id=pk) if pk else queryset.none()
        category = request.query_params.get("category")
        if category:
            queryset = queryset.filter(category=category)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-created_at", "id"), request, view=self)
        return paginator.get_paginated_response(MediaAssetSerializer(page, many=True).data)

    def post(self, request):
        serializer = PatientDocumentUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        patient = self.get_patient(data["patient"])
        if patient is None:
            return Response({"detail": "Patient not found."}, status=status.HTTP_404_NOT_FOUND)
        if not has_consent(patient, CONSENT_DOCUMENT_STORAGE):
            return Response(CONSENT_REQUIRED, status=status.HTTP_409_CONFLICT)
        try:
            asset = services.store_upload(
                data["file"],
                category=data["category"],
                purpose=MediaAsset.PURPOSE_RECORD,
                uploaded_by=request.user,
                patient=patient,
                description=data.get("description", ""),
                attached=True,
            )
        except UploadRejected as exc:
            return rejected(exc)
        return Response(MediaAssetSerializer(asset).data, status=status.HTTP_201_CREATED)


def document_in_use(asset: MediaAsset) -> str | None:
    """Why this document cannot be deleted, if it cannot. Resolved through the
    app registry: the lab tables live in ``modules``, which core never imports."""
    LabResult = apps.get_model("labs", "LabResult")
    LabReview = apps.get_model("labs", "LabReview")
    if LabResult.objects.filter(source_document=asset).exists():
        return "Verified lab results were taken from this report; it is their source and stays on her record."
    if LabReview.objects.filter(document=asset, status=LabReview.STATUS_PENDING).exists():
        return "A lab review is waiting on this report. Reject the review instead."
    return None


class DocumentDetailView(StaffMediaView):
    def get(self, request, asset_id):
        asset = self.get_asset(asset_id)
        if asset is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(MediaAssetSerializer(asset).data)

    def delete(self, request, asset_id):
        asset = self.get_asset(asset_id)
        if asset is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        reason = document_in_use(asset)
        if reason:
            return Response({"detail": reason}, status=status.HTTP_409_CONFLICT)
        services.soft_delete(asset, by=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class DocumentFileLinkView(StaffMediaView):
    def get(self, request, asset_id):
        asset = self.get_asset(asset_id)
        if asset is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(links.mint_link(asset, request=request))


class ExtractionCreateView(StaffMediaView):
    """Upload to pre-fill the onboarding form (steps 1 and 2). The file is
    held unattached; the onboarding Save attaches it (with consent) or removes
    it, and an unsaved one expires after 24 hours."""

    parser_classes = [SafeMultiPartParser, SafeFormParser]
    throttle_classes = UPLOAD_THROTTLES

    def post(self, request):
        org = request.user.organization
        if org is None:
            return Response({"detail": "This account is not attached to a hospital."}, status=404)
        serializer = PrefillExtractionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        purpose = serializer.validated_data["purpose"]
        try:
            asset = services.store_upload(
                serializer.validated_data["file"],
                category=services.PURPOSE_TO_CATEGORY[purpose],
                purpose=MediaAsset.PURPOSE_PREFILL,
                uploaded_by=request.user,
                organization=org,
            )
        except UploadRejected as exc:
            return rejected(exc)
        extraction = services.start_extraction(asset, purpose=purpose, requested_by=request.user)
        return accepted(extraction, document=MediaAssetSerializer(asset).data)


class ExtractionDetailView(StaffMediaView):
    def get(self, request, extraction_id):
        pk = as_uuid(extraction_id)
        extraction = self.scope_to_organization(DocumentExtraction.objects.all()).filter(pk=pk).first() if pk else None
        if extraction is None:
            return Response(JOB_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(DocumentExtractionSerializer(extraction).data)


def her_rows(method):
    """Run a handler under ``bypass_rls()`` -- her pre-hospital upload belongs
    to no hospital, so no tenant session can see it -- after authentication
    and permissions have run (never around them: a refused or signed-out
    request must fail as a clean 401/403, not inside the bypass transaction).
    Every query in such a handler filters on ``request.user`` itself."""

    @functools.wraps(method)
    def wrapper(self, request, *args, **kwargs):
        with bypass_rls():
            return method(self, request, *args, **kwargs)

    return wrapper


class MySelfView(APIView):
    """Her own documents (see ``PatientSelfView``). Handlers use ``@her_rows``."""

    permission_classes = [IsAuthenticated, IsPatient]


class MyProfileExtractionCreateView(MySelfView):
    """Her ID card, read to pre-fill ``my-profile``. Hers alone (no hospital).
    ``PATCH /api/my-profile/`` with ``id_document`` keeps it (she agreed to
    document storage) or removes it; unsaved, it expires after 24 hours."""

    parser_classes = [SafeMultiPartParser, SafeFormParser]
    throttle_classes = UPLOAD_THROTTLES

    @her_rows
    def post(self, request):
        serializer = UploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            asset = services.store_upload(
                serializer.validated_data["file"],
                category=MediaAsset.CATEGORY_ID_DOCUMENT,
                purpose=MediaAsset.PURPOSE_PREFILL,
                uploaded_by=request.user,
                owner=request.user,
            )
        except UploadRejected as exc:
            return rejected(exc)
        extraction = services.start_extraction(
            asset, purpose=DocumentExtraction.PURPOSE_ID_DOCUMENT, requested_by=request.user
        )
        return accepted(extraction, document=MediaAssetSerializer(asset).data)


class MyProfileExtractionDetailView(MySelfView):
    @her_rows
    def get(self, request, extraction_id):
        pk = as_uuid(extraction_id)
        extraction = (
            DocumentExtraction.objects.filter(
                pk=pk, owner=request.user, purpose=DocumentExtraction.PURPOSE_ID_DOCUMENT
            ).first()
            if pk
            else None
        )
        if extraction is None:
            return Response(JOB_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(DocumentExtractionSerializer(extraction).data)
