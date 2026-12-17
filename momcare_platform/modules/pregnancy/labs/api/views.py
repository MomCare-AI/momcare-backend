"""Lab review and lab result endpoints, and her "My Documents" (Phase 6).

Web (hospital staff; scoped to the caller's hospital before every lookup, so
another hospital's review/result is 404):

- ``GET|POST /api/lab-reviews/`` -- the queue (``?status=``, ``?patient=``,
  ``?assigned_to=me``); staff upload a report for a patient (202).
- ``GET|PATCH /api/lab-reviews/{id}/`` -- the photo link beside the fields;
  save corrections.
- ``POST /api/lab-reviews/{id}/verify/`` and ``/reject/``.
- ``GET /api/lab-results/`` and ``GET /api/lab-results/trend/``.

Reading the queue is any hospital staff role; changing a review (edit, verify,
reject) is ``IsClinician | IsHospitalAdmin``, the same gate as the risk review
workflow.

Mobile (hers): ``GET|POST /api/my-documents/`` (POST = upload a lab report),
``GET /api/my-documents/{id}/``, ``GET /api/my-documents/{id}/file-link/``,
``GET /api/my-lab-results/`` and ``GET /api/my-lab-results/trend/``. Like every
``PatientSelfView`` these run under ``bypass_rls()`` (her ID document belongs to
no hospital) and every query is filtered on her own account.
"""

from __future__ import annotations

from django.db import transaction
from django.db.models import Prefetch, Q
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.parsers import SafeFormParser, SafeJSONParser, SafeMultiPartParser
from momcare_platform.core.common.permissions import IsClinician, IsHospitalAdmin, IsHospitalStaff, IsPatient
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin, scope_to_assigned_staff
from momcare_platform.core.media import links
from momcare_platform.core.media import services as media_services
from momcare_platform.core.media.api.serializers import MediaAssetSerializer
from momcare_platform.core.media.api.views import CONSENT_REQUIRED, UPLOAD_THROTTLES, as_uuid, her_rows, rejected
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.ocr.parsers import ANALYTES_BY_CODE
from momcare_platform.core.media.validation import UploadRejected
from momcare_platform.core.patients.consents import has_consent
from momcare_platform.core.patients.models import CONSENT_DOCUMENT_STORAGE, Patient, Pregnancy
from momcare_platform.modules.pregnancy.labs import services
from momcare_platform.modules.pregnancy.labs.api.serializers import (
    FieldsUpdateSerializer,
    LabResultSerializer,
    LabReviewDetailSerializer,
    LabReviewSerializer,
    LabUploadSerializer,
    MyLabResultSerializer,
    RejectSerializer,
    StaffLabUploadSerializer,
    VerifySerializer,
)
from momcare_platform.modules.pregnancy.labs.models import LabResult, LabReview

REVIEW_NOT_FOUND = {"detail": "Lab review not found."}
ENROLMENT_REQUIRED = {
    "detail": "Your hospital needs to enrol your pregnancy before you can send lab reports.",
    "code": "enrolment_required",
}
MY_CONSENT_REQUIRED = {
    "detail": "Turn on 'Store my documents' in your consents to send a lab report.",
    "code": "consent_required",
    "consent_purpose": CONSENT_DOCUMENT_STORAGE,
}


def _review_response(review, request, *, code=status.HTTP_200_OK) -> Response:
    body = LabReviewDetailSerializer(review).data
    # The photo beside the fields: a fresh 5-minute link, minted after the
    # scope check that found this review (and written to the audit log).
    document = review.document
    body["file_link"] = links.mint_link(document, request=request) if document.has_file else None
    return Response(body, status=code)


def _verify_payload(review, data) -> tuple[list, object]:
    """Verify's results/date: from the request, else the review's current fields."""
    fields = services.current_fields(review)
    results = data.get("results")
    if results is None:
        results = [
            {
                k: r.get(k)
                for k in (
                    "analyte",
                    "value",
                    "unit",
                    "reference_low",
                    "reference_high",
                    "reference_text",
                    "original_value",
                    "original_unit",
                )
            }
            for r in fields.get("results", [])
            if isinstance(r, dict)
        ]
    collected = data.get("collected_on")
    if not collected:
        stored = fields.get("collected_on")
        collected = stored.get("value") if isinstance(stored, dict) else stored
    return results, collected


class LabView(FeatureGatedView, OrganizationScopedQuerysetMixin, APIView):
    feature_key = "lab_documents"  # Phase 16 switch

    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "organization"
    # Changing a review is clinical work.
    write_permissions = [IsAuthenticated, (IsClinician | IsHospitalAdmin)]

    def reviews(self):
        return self.scope_to_organization(LabReview.objects.all()).select_related(
            "patient", "extraction", "uploaded_by", "reviewed_by", "edited_by", "document"
        )

    def get_review(self, review_id):
        pk = as_uuid(review_id)
        return self.reviews().filter(pk=pk).first() if pk else None

    def results(self):
        return self.scope_to_organization(LabResult.objects.all()).prefetch_related("verified_by")

    def get_patient(self, patient_id):
        pk = as_uuid(patient_id)
        org_id = self.request.user.organization_id
        if pk is None or org_id is None:
            return None
        return Patient.objects.filter(pk=pk, location__organization_id=org_id).select_related("location").first()


class LabReviewListCreateView(LabView):
    parser_classes = [SafeMultiPartParser, SafeFormParser]
    throttle_classes = UPLOAD_THROTTLES

    def get(self, request):
        queryset = self.reviews()
        params = request.query_params
        if params.get("status"):
            queryset = queryset.filter(status=params["status"])
        if params.get("patient"):
            pk = as_uuid(params["patient"])
            queryset = queryset.filter(patient_id=pk) if pk else queryset.none()
        queryset = scope_to_assigned_staff(queryset, request, path_prefix="pregnancy__")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-created_at", "id"), request, view=self)
        return paginator.get_paginated_response(LabReviewSerializer(page, many=True).data)

    def post(self, request):
        serializer = StaffLabUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        patient = self.get_patient(serializer.validated_data["patient"])
        if patient is None:
            return Response({"detail": "Patient not found."}, status=status.HTTP_404_NOT_FOUND)
        if not has_consent(patient, CONSENT_DOCUMENT_STORAGE):
            return Response(CONSENT_REQUIRED, status=status.HTTP_409_CONFLICT)
        try:
            asset = media_services.store_upload(
                serializer.validated_data["file"],
                category=MediaAsset.CATEGORY_LAB_REPORT,
                purpose=MediaAsset.PURPOSE_LAB_REVIEW,
                uploaded_by=request.user,
                patient=patient,
                attached=True,
                check_report_photo=True,
            )
        except UploadRejected as exc:
            return rejected(exc)
        pregnancy = patient.pregnancies.filter(status=Pregnancy.STATUS_ACTIVE).first()
        review = services.open_review(
            asset=asset, patient=patient, pregnancy=pregnancy, source=LabReview.SOURCE_STAFF, uploaded_by=request.user
        )
        return _review_response(review, request, code=status.HTTP_202_ACCEPTED)


class LabReviewDetailView(LabView):
    parser_classes = [SafeJSONParser]

    def get_permissions(self):
        if self.request.method == "PATCH":
            return [p() for p in self.write_permissions]
        return super().get_permissions()

    def get(self, request, review_id):
        review = self.get_review(review_id)
        if review is None:
            return Response(REVIEW_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return _review_response(review, request)

    def patch(self, request, review_id):
        review = self.get_review(review_id)
        if review is None:
            return Response(REVIEW_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = FieldsUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        current = services.current_fields(review)
        fields = {
            **{k: v for k, v in current.items() if k not in ("results", "collected_on")},
            "results": data["results"],
            "collected_on": data["collected_on"].isoformat() if data.get("collected_on") else None,
        }
        try:
            services.save_fields(review, fields=fields, by=request.user)
        except services.LabReviewError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return _review_response(review, request)


class LabReviewVerifyView(LabView):
    parser_classes = [SafeJSONParser]

    def get_permissions(self):
        return [p() for p in self.write_permissions]

    def post(self, request, review_id):
        review = self.get_review(review_id)
        if review is None:
            return Response(REVIEW_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = VerifySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                # Read the saved fields under the row lock Verify takes (review
                # batch 48): read before it, a correction PATCHed in between was
                # verified away by the older values.
                locked = (
                    LabReview.objects.select_for_update(of=("self",)).select_related("extraction").get(pk=review.pk)
                )
                results, collected = _verify_payload(locked, serializer.validated_data)
                outcome = services.verify(locked, results=results, collected_on=collected, by=request.user)
        except services.LabReviewError as exc:
            if exc.errors:
                return Response(exc.errors, status=status.HTTP_400_BAD_REQUEST)
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        reading = outcome["reading"]
        assessment = reading.risk_assessments.order_by("-assessed_at").first() if reading else None
        body = LabReviewDetailSerializer(outcome["review"]).data
        body["reading"] = (
            {
                "id": str(reading.pk),
                "recorded_at": reading.recorded_at,
                "hemoglobin": str(reading.hemoglobin) if reading.hemoglobin is not None else None,
                "blood_glucose": str(reading.blood_glucose) if reading.blood_glucose is not None else None,
                "glucose_context": reading.glucose_context,
                **{
                    field: str(getattr(reading, field)) if getattr(reading, field) is not None else None
                    for field in (
                        "systolic_bp",
                        "diastolic_bp",
                        "heart_rate",
                        "respiratory_rate",
                        "body_temp_f",
                        "spo2",
                    )
                },
                "risk_assessment_id": str(assessment.pk) if assessment else None,
                "final_risk_level": assessment.final_risk_level if assessment else None,
            }
            if reading
            else None
        )
        body["reading_note"] = outcome["reading_note"]
        return Response(body)


class LabReviewRejectView(LabView):
    parser_classes = [SafeJSONParser]

    def get_permissions(self):
        return [p() for p in self.write_permissions]

    def post(self, request, review_id):
        review = self.get_review(review_id)
        if review is None:
            return Response(REVIEW_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = RejectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            review = services.reject(
                review,
                reason=serializer.validated_data["reason"].strip(),
                by=request.user,
                wrong_patient=serializer.validated_data["wrong_patient"],
            )
        except services.LabReviewError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(LabReviewDetailSerializer(self.get_review(review.pk)).data)


def _filter_results(queryset, params):
    analyte = params.get("analyte")
    if analyte:
        queryset = queryset.filter(analyte=analyte)
    return queryset


def _trend(queryset, analyte: str) -> dict:
    meta = ANALYTES_BY_CODE[analyte]
    points = [
        {
            "collected_on": r.collected_on,
            # A string, like every decimal this API returns (never a float).
            "value": str(r.value),
            "unit": r.unit,
            "out_of_reference": r.out_of_reference,
            "lab_result_id": str(r.pk),
        }
        for r in queryset.filter(analyte=analyte).order_by("collected_on", "created_at")
    ]
    return {"analyte": analyte, "label": meta.label, "unit": meta.unit, "count": len(points), "points": points}


ANALYTE_REQUIRED = {"analyte": [f"Required. One of: {', '.join(sorted(ANALYTES_BY_CODE))}."]}


class LabResultListView(LabView):
    def get(self, request):
        queryset = _filter_results(self.results(), request.query_params)
        if request.query_params.get("patient"):
            pk = as_uuid(request.query_params["patient"])
            queryset = queryset.filter(patient_id=pk) if pk else queryset.none()
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-collected_on", "-created_at", "id"), request, view=self)
        return paginator.get_paginated_response(LabResultSerializer(page, many=True).data)


class LabTrendView(LabView):
    def get(self, request):
        analyte = request.query_params.get("analyte")
        if analyte not in ANALYTES_BY_CODE:
            return Response(ANALYTE_REQUIRED, status=status.HTTP_400_BAD_REQUEST)
        patient = self.get_patient(request.query_params.get("patient"))
        if patient is None:
            return Response({"detail": "Patient not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(_trend(self.results().filter(patient=patient), analyte))


# ── Hers (mobile) ─────────────────────────────────────────────────────────────


class MyView(FeatureGatedView, APIView):
    """Hers: handlers run under ``@her_rows`` (bypass after authentication)
    and every query filters on ``request.user``."""

    feature_key = "lab_documents"  # Phase 16 switch (no hospital yet: nothing to switch)

    permission_classes = [IsAuthenticated, IsPatient]

    def my_documents(self):
        user = self.request.user
        return (
            MediaAsset.objects.filter(Q(owner=user) | Q(patient__user=user))
            .filter(is_deleted=False, attached_at__isnull=False)
            # Her list read each row's patient and latest review one by one
            # (two queries a row, review batch 48).
            .select_related("uploaded_by", "patient")
            .prefetch_related(
                Prefetch("lab_reviews", queryset=LabReview.objects.order_by("-created_at"), to_attr="reviews_newest")
            )
        )

    def my_document(self, asset_id):
        pk = as_uuid(asset_id)
        return self.my_documents().filter(pk=pk).first() if pk else None


def _my_document_body(asset, user) -> dict:
    body = MediaAssetSerializer(asset).data
    # Review batch 43: a report staff uploaded for her carried that clinician's
    # user id (and e-mail, when the account had no name). Her app says only who,
    # as her lab results do ("no staff names" there, MyLabResultSerializer).
    # Same shape as before (the app reads ``uploaded_by.name``), never an id.
    if asset.uploaded_by_id is not None:
        body["uploaded_by"] = {"id": None, "name": "You" if asset.uploaded_by_id == user.pk else "Your care team"}
    newest = getattr(asset, "reviews_newest", None)
    review = (
        newest[0] if newest else (None if newest is not None else asset.lab_reviews.order_by("-created_at").first())
    )
    body["lab_review"] = (
        {
            "id": str(review.pk),
            "status": review.status,
            "status_display": review.get_status_display(),
            "reject_reason": review.reject_reason,
            "reviewed_at": review.reviewed_at,
            # 10 Dec 2026: sent back by the automatic checks (labs/checks.py) --
            # her app shows reject_reason with an "Upload again" button.
            "auto_check": review.auto_check,
            # Only for her own upload: a report staff filed is theirs to redo.
            "upload_again": review.status == LabReview.STATUS_REJECTED
            and review.source == LabReview.SOURCE_PATIENT_APP,
        }
        if review
        else None
    )
    return body


class MyDocumentListCreateView(MyView):
    parser_classes = [SafeMultiPartParser, SafeFormParser]
    throttle_classes = UPLOAD_THROTTLES

    @her_rows
    def get(self, request):
        queryset = self.my_documents()
        if request.query_params.get("category"):
            queryset = queryset.filter(category=request.query_params["category"])
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-created_at", "id"), request, view=self)
        return paginator.get_paginated_response([_my_document_body(a, request.user) for a in page])

    @her_rows
    def post(self, request):
        """Upload Lab Report: her enrolled pregnancy (D18) and her consent to
        store documents (D22) are both required."""
        pregnancy = (
            Pregnancy.objects.filter(
                patient__user=request.user, patient__is_active=True, status=Pregnancy.STATUS_ACTIVE
            )
            .select_related("patient", "patient__location", "patient__organization")
            .first()
        )
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        patient = pregnancy.patient
        if not has_consent(patient, CONSENT_DOCUMENT_STORAGE):
            return Response(MY_CONSENT_REQUIRED, status=status.HTTP_409_CONFLICT)
        serializer = LabUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            asset = media_services.store_upload(
                serializer.validated_data["file"],
                category=MediaAsset.CATEGORY_LAB_REPORT,
                purpose=MediaAsset.PURPOSE_LAB_REVIEW,
                uploaded_by=request.user,
                patient=patient,
                owner=request.user,
                attached=True,
                check_report_photo=True,
            )
        except UploadRejected as exc:
            return rejected(exc)
        review = services.open_review(
            asset=asset,
            patient=patient,
            pregnancy=pregnancy,
            source=LabReview.SOURCE_PATIENT_APP,
            uploaded_by=request.user,
        )
        # She sees that it was received and is waiting -- never the raw OCR
        # values: only a clinician's Verify makes them results.
        body = _my_document_body(asset, request.user)
        body["extraction"] = {
            "id": str(review.extraction_id),
            "status": review.extraction.status if review.extraction else None,
        }
        return Response(body, status=status.HTTP_202_ACCEPTED)


class MyDocumentDetailView(MyView):
    @her_rows
    def get(self, request, asset_id):
        asset = self.my_document(asset_id)
        if asset is None:
            return Response({"detail": "Document not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(_my_document_body(asset, request.user))


class MyDocumentFileLinkView(MyView):
    @her_rows
    def get(self, request, asset_id):
        asset = self.my_document(asset_id)
        if asset is None:
            return Response({"detail": "Document not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(links.mint_link(asset, request=request))


class MyLabResultListView(MyView):
    def my_results(self):
        return LabResult.objects.filter(patient__user=self.request.user)

    @her_rows
    def get(self, request):
        queryset = _filter_results(self.my_results(), request.query_params)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-collected_on", "-created_at", "id"), request, view=self)
        return paginator.get_paginated_response(MyLabResultSerializer(page, many=True).data)


class MyLabTrendView(MyLabResultListView):
    @her_rows
    def get(self, request):
        analyte = request.query_params.get("analyte")
        if analyte not in ANALYTES_BY_CODE:
            return Response(ANALYTE_REQUIRED, status=status.HTTP_400_BAD_REQUEST)
        return Response(_trend(self.my_results(), analyte))
