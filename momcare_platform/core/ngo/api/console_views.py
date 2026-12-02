"""Platform Admin -- NGO Applications (Phase 10A).

The console's NGO screens, on the Phase 9 base (``PlatformConsoleView``:
platform admin only, the whole dispatch in ``bypass_rls()``). The rules are in
``ngo/review.py``; every real change is written to ``PlatformAuditLog`` and
sends one email. No clinical data exists on an NGO, and none is serialised.
"""

from __future__ import annotations

from django.db.models import Q
from rest_framework import status
from rest_framework.response import Response

from momcare_platform.core.media import links
from momcare_platform.core.ngo import review
from momcare_platform.core.ngo.api.serializers import (
    DecisionInputSerializer,
    DocumentRejectSerializer,
    InfoRequestInputSerializer,
    InfoRequestSerializer,
    NgoDetailSerializer,
    NgoDocumentSerializer,
    NgoListSerializer,
)
from momcare_platform.core.ngo.models import Ngo, NgoDocument
from momcare_platform.core.platform_admin.api.console_views import PlatformConsoleView, as_uuid

NGO_NOT_FOUND = {"detail": "NGO application not found."}
DOCUMENT_NOT_FOUND = {"detail": "Document not found."}


def _ngos():
    return Ngo.objects.select_related("admin1", "admin2", "reviewed_by", "admin_user")


def get_ngo(ngo_id) -> Ngo | None:
    pk = as_uuid(ngo_id)
    return _ngos().filter(pk=pk).first() if pk else None


def filter_ngos(queryset, params):
    status_param = (params.get("status") or "").strip()
    if status_param:
        statuses = [s for s in status_param.split(",") if s in dict(Ngo.STATUS_CHOICES)]
        queryset = queryset.filter(status__in=statuses)
    search = (params.get("search") or "").strip()
    if search:
        queryset = queryset.filter(
            Q(name__icontains=search)
            | Q(email__icontains=search)
            | Q(registration_number__icontains=search)
            | Q(rep_email__icontains=search)
            | Q(rep_name__icontains=search)
            | Q(admin1__name__icontains=search)
            | Q(admin2__name__icontains=search)
        )
    return queryset


def _refused(exc: review.NgoReviewRefused, ngo: Ngo) -> Response:
    return Response({"detail": str(exc), "code": exc.code, "status": ngo.status}, status=exc.status)


class NgoListView(PlatformConsoleView):
    """``GET /api/platform-admin/ngos/`` -- ``?status=pending[,under_review...]``,
    ``?search=`` (name, emails, registration number, representative, area),
    ``?ordering=``."""

    ordering_fields = ("name", "created_at", "status", "reviewed_at")
    ordering = ("-created_at",)

    def get(self, request):
        return self.paginate(self.order(filter_ngos(_ngos(), request.query_params)), NgoListSerializer)


class NgoDetailView(PlatformConsoleView):
    def get(self, request, ngo_id):
        ngo = get_ngo(ngo_id)
        if ngo is None:
            return Response(NGO_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(NgoDetailSerializer(ngo).data)


class NgoDecisionView(PlatformConsoleView):
    """``POST .../ngos/{id}/start-review|approve|reject|suspend|reactivate/``
    with ``{note}``. 400 ``invalid_transition`` / ``reason_required`` /
    ``documents_not_verified`` / ``note_too_long``; 409 ``admin_email_taken``."""

    decision_action = ""

    def post(self, request, ngo_id):
        ngo = get_ngo(ngo_id)
        if ngo is None:
            return Response(NGO_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = DecisionInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            result = review.decide(
                ngo, self.decision_action, by=request.user, note=body.validated_data["note"], request=request
            )
        except review.NgoReviewRefused as exc:
            return _refused(exc, ngo)
        return Response(
            {
                **NgoDetailSerializer(get_ngo(ngo.pk)).data,
                "decision": {
                    "action": self.decision_action,
                    "from_status": result["from_status"],
                    "to_status": result["to_status"],
                },
                "email_sent": result["email_status"] in ("sent", "queued"),
                "email_status": result["email_status"],
            }
        )


class NgoDocumentBase(PlatformConsoleView):
    def lookup(self, ngo_id, document_id):
        ngo = get_ngo(ngo_id)
        if ngo is None:
            return None, None, Response(NGO_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        pk = as_uuid(document_id)
        document = ngo.documents.select_related("asset").filter(pk=pk).first() if pk else None
        if document is None:
            return ngo, None, Response(DOCUMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return ngo, document, None


class NgoDocumentDecisionView(NgoDocumentBase):
    """``POST .../ngos/{id}/documents/{doc_id}/verify|reject/`` (reject needs
    ``{reason}``). Only while the application is under review."""

    verify = True

    def post(self, request, ngo_id, document_id):
        ngo, document, error = self.lookup(ngo_id, document_id)
        if error is not None:
            return error
        assert ngo is not None and document is not None  # noqa: S101 - error returned above otherwise
        reason = ""
        if not self.verify:
            body = DocumentRejectSerializer(data=request.data)
            body.is_valid(raise_exception=True)
            reason = body.validated_data["reason"]
        try:
            review.decide_document(ngo, document, self.verify, by=request.user, reason=reason, request=request)
        except review.NgoReviewRefused as exc:
            return _refused(exc, ngo)
        document.refresh_from_db()
        return Response(
            {
                "document": NgoDocumentSerializer(document).data,
                "application": NgoDetailSerializer(get_ngo(ngo.pk)).data,
            }
        )


class NgoDocumentFileLinkView(NgoDocumentBase):
    """``GET .../ngos/{id}/documents/{doc_id}/file-link/`` -- a 5-minute signed
    link (every mint written to the AuditLog), or ``link: null`` once the file
    has gone."""

    def get(self, request, ngo_id, document_id):
        _ngo, document, error = self.lookup(ngo_id, document_id)
        if error is not None:
            return error
        assert document is not None  # noqa: S101
        if not document.asset.has_file:
            return Response({"document_id": str(document.pk), "link": None})
        return Response({"document_id": str(document.pk), "link": links.mint_link(document.asset, request=request)})


class NgoInfoRequestView(PlatformConsoleView):
    """``POST .../ngos/{id}/request-info/ {message}`` -- emails the applicant and
    keeps the message on the application. Pending or under review only."""

    def post(self, request, ngo_id):
        ngo = get_ngo(ngo_id)
        if ngo is None:
            return Response(NGO_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = InfoRequestInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            row = review.request_info(ngo, body.validated_data["message"], by=request.user, request=request)
        except review.NgoReviewRefused as exc:
            return _refused(exc, ngo)
        return Response(
            {
                "info_request": InfoRequestSerializer(row).data,
                "application": NgoDetailSerializer(get_ngo(ngo.pk)).data,
                "email_sent": row.email_status in ("sent", "queued"),
            },
            status=status.HTTP_201_CREATED,
        )


__all__ = ["NgoDocument"]
