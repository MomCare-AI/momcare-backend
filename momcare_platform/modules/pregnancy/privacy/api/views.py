"""Data-rights endpoints (Phase 13).

Mobile (her own; ``PatientSelfView`` pattern -- under ``bypass_rls()``, every
query filtered on ``user=request.user``, because a woman who was never enrolled
has no hospital for a tenant session to see):

- ``POST /api/my-data-export/`` -> 202, ``GET /api/my-data-export/`` (latest)
- ``POST /api/my-account/closure/`` -> 201, ``GET /api/my-account/closure/`` (latest)

Web, hospital administrator (scoped to the caller's hospital, then looked up;
another hospital's request is 404):

- ``GET /api/account-closures/``, ``GET /api/account-closures/{id}/``,
  ``POST …/{id}/complete/``, ``POST …/{id}/reject/``

Console, platform admin (``PlatformConsoleView``; only requests with **no
hospital** -- a woman no hospital ever had; a hospital's patients are its own
administrator's to decide): the same four under ``/api/platform-admin/account-closures/``.
"""

from __future__ import annotations

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsHospitalAdmin, IsPatient
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin
from momcare_platform.core.media import links
from momcare_platform.core.organization.models import AuditLog
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.platform_admin import audit as platform_audit
from momcare_platform.core.platform_admin.api.console_views import PlatformConsoleView
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.privacy import closure as closure_service
from momcare_platform.modules.pregnancy.privacy import data_export
from momcare_platform.modules.pregnancy.privacy.models import AccountClosureRequest, PatientDataExport
from momcare_platform.modules.pregnancy.shared import as_uuid

NOT_FOUND = {"detail": "Not found."}
NO_EXPORT = {"detail": "You have not asked for your data yet."}
NO_CLOSURE = {"detail": "You have not asked to close your account."}


# ── OpenAPI documentation (the payloads are built by hand below) ─────────────


class _LinkDoc(serializers.Serializer):
    url = serializers.URLField()
    expires_in = serializers.IntegerField(help_text="Seconds the link works (5 minutes).")
    mime_type = serializers.CharField()
    filename = serializers.CharField()


DATA_EXPORT_STATUSES = ("queued", "running", "ready", "failed", "expired")


class DataExportDoc(serializers.Serializer):
    id = serializers.UUIDField()
    status = serializers.ChoiceField(choices=DATA_EXPORT_STATUSES)
    error = serializers.CharField()
    sections = serializers.DictField(child=serializers.IntegerField(), help_text="Entries per section of the file.")
    created_at = serializers.DateTimeField()
    finished_at = serializers.DateTimeField(allow_null=True)
    expires_at = serializers.DateTimeField(allow_null=True)
    size_bytes = serializers.IntegerField(allow_null=True)
    filename = serializers.CharField()
    format = serializers.CharField()
    download = _LinkDoc(allow_null=True)


class HerClosureDoc(serializers.Serializer):
    id = serializers.UUIDField()
    status = serializers.ChoiceField(choices=AccountClosureRequest.STATUS_CHOICES)
    status_text = serializers.CharField()
    reason = serializers.CharField()
    created_at = serializers.DateTimeField()
    decided_at = serializers.DateTimeField(allow_null=True)
    decision_note = serializers.CharField()
    decided_by = serializers.CharField()
    what_happens = serializers.CharField()


class _AccountDoc(serializers.Serializer):
    id = serializers.UUIDField()
    email = serializers.EmailField()
    name = serializers.CharField()
    phone = serializers.CharField()
    is_active = serializers.BooleanField()


class _PatientRefDoc(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    mrn = serializers.CharField()


class _PersonDoc(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()


class StaffClosureDoc(serializers.Serializer):
    id = serializers.UUIDField()
    status = serializers.ChoiceField(choices=AccountClosureRequest.STATUS_CHOICES)
    reason = serializers.CharField()
    created_at = serializers.DateTimeField()
    account = _AccountDoc()
    patient = _PatientRefDoc(allow_null=True)
    decided_by = _PersonDoc(allow_null=True)
    decided_at = serializers.DateTimeField(allow_null=True)
    decision_note = serializers.CharField()
    summary = serializers.DictField()


class ErrorDoc(serializers.Serializer):
    detail = serializers.CharField()
    code = serializers.CharField(required=False)


STATUS_FILTER = OpenApiParameter("status", str, enum=[c for c, _ in AccountClosureRequest.STATUS_CHOICES])


def _error(exc: closure_service.ClosureError) -> Response:
    body = {"detail": exc.detail}
    if exc.code:
        body["code"] = exc.code
    return Response(body, status=exc.status)


# ── Her data export ──────────────────────────────────────────────────────────


def export_payload(export: PatientDataExport, request) -> dict:
    asset = export.asset
    # Review batch 61: past its expiry it is "expired" before the cleanup runs.
    available = (
        export.status == PatientDataExport.STATUS_READY
        and asset is not None
        and asset.has_file
        and (asset.expires_at is None or asset.expires_at > timezone.now())
    )
    expired = export.status == PatientDataExport.STATUS_READY and not available
    file = asset if available else None
    return {
        "id": str(export.pk),
        "status": "expired" if expired else export.status,
        "error": export.error,
        "sections": export.section_counts,
        "created_at": export.created_at,
        "finished_at": export.finished_at,
        "expires_at": file.expires_at if file else None,
        "size_bytes": file.size_bytes if file else None,
        "filename": file.original_filename if file else "",
        "format": "application/json",
        # Minted (and audited) only for her, only while the file exists.
        "download": links.mint_link(file, request=request) if file else None,
    }


class DataExportThrottle(UserRateThrottle):
    scope = "data_export"

    def allow_request(self, request, view):
        if request.method != "POST":
            return True
        return super().allow_request(request, view)


class HerBase(APIView):
    permission_classes = [IsAuthenticated, IsPatient]

    def dispatch(self, request, *args, **kwargs):
        with bypass_rls():
            return super().dispatch(request, *args, **kwargs)


class MyDataExportView(HerBase):
    throttle_classes = [*api_settings.DEFAULT_THROTTLE_CLASSES, DataExportThrottle]

    @extend_schema(tags=["my-data"], responses={200: DataExportDoc, 404: ErrorDoc})
    def get(self, request):
        export = (
            PatientDataExport.objects.filter(user=request.user).select_related("asset").order_by("-created_at").first()
        )
        if export is None:
            return Response(NO_EXPORT, status=status.HTTP_404_NOT_FOUND)
        return Response(export_payload(export, request))

    @extend_schema(tags=["my-data"], request=None, responses={202: DataExportDoc, 409: ErrorDoc})
    def post(self, request):
        # Her user row locked first: a double tap passed the check twice and
        # built (and stored) her data twice.
        User.objects.select_for_update().filter(pk=request.user.pk).first()
        live = data_export.live_export_for(request.user)
        if live is not None:
            return Response(
                {"detail": "Your data is already being gathered.", "code": "export_in_progress", "id": str(live.pk)},
                status=status.HTTP_409_CONFLICT,
            )
        export = data_export.request_export(request.user)
        closure_service.audit(
            user=request.user,
            closure_id=export.pk,
            action=AuditLog.ACTION_CREATE,
            request=request,
            resource=data_export.AUDIT_RESOURCE,
        )
        export.refresh_from_db()
        return Response(export_payload(export, request), status=status.HTTP_202_ACCEPTED)


# ── Her account closure ──────────────────────────────────────────────────────

STATUS_TEXT = {
    AccountClosureRequest.STATUS_PENDING: "Your request is waiting for a decision.",
    AccountClosureRequest.STATUS_COMPLETED: "Your account is closed.",
    AccountClosureRequest.STATUS_REJECTED: "Your request was not accepted.",
}


def her_closure_payload(closure: AccountClosureRequest) -> dict:
    return {
        "id": str(closure.pk),
        "status": closure.status,
        "status_text": STATUS_TEXT[closure.status],
        "reason": closure.reason,
        "created_at": closure.created_at,
        "decided_at": closure.decided_at,
        "decision_note": closure.decision_note if closure.status == AccountClosureRequest.STATUS_REJECTED else "",
        "decided_by": "your hospital" if closure.organization_id else "MomCare",
        "what_happens": (
            "Your sign-in is removed and your name, phone, date of birth and address are cleared from your "
            "account. Your hospital keeps your medical record, as the law and good care require."
        ),
    }


class ClosureRequestSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    confirm = serializers.BooleanField()

    def validate_confirm(self, value):
        if value is not True:
            raise serializers.ValidationError("Confirm that you want your account closed.")
        return value


class MyAccountClosureView(HerBase):
    @extend_schema(tags=["my-data"], responses={200: HerClosureDoc, 404: ErrorDoc})
    def get(self, request):
        closure = AccountClosureRequest.objects.filter(user=request.user).order_by("-created_at").first()
        if closure is None:
            return Response(NO_CLOSURE, status=status.HTTP_404_NOT_FOUND)
        return Response(her_closure_payload(closure))

    @extend_schema(tags=["my-data"], request=ClosureRequestSerializer, responses={201: HerClosureDoc, 409: ErrorDoc})
    def post(self, request):
        serializer = ClosureRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            closure = closure_service.request_closure(
                request.user, reason=serializer.validated_data["reason"], request=request
            )
        except closure_service.ClosureError as exc:
            return _error(exc)
        return Response(her_closure_payload(closure), status=status.HTTP_201_CREATED)


# ── Deciding: hospital administrator and platform admin ─────────────────────


def _person(user) -> dict | None:
    if user is None:
        return None
    return {"id": str(user.pk), "name": user.full_name or user.email}


def staff_closure_payload(closure: AccountClosureRequest, *, patients: dict | None = None) -> dict:
    user = closure.user
    patient = (patients or {}).get(closure.user_id)
    return {
        "id": str(closure.pk),
        "status": closure.status,
        "reason": closure.reason,
        "created_at": closure.created_at,
        "account": {
            "id": str(user.pk),
            "email": user.email,
            "name": user.full_name,
            "phone": user.phone or "",
            "is_active": user.is_active,
        },
        # Her record at this hospital, if she has one (looked up in the
        # caller's own scope; never another hospital's).
        "patient": (
            {"id": str(patient.pk), "name": patient.full_name, "mrn": patient.mrn or ""}
            if patient is not None
            else None
        ),
        "decided_by": _person(closure.decided_by),
        "decided_at": closure.decided_at,
        "decision_note": closure.decision_note,
        "summary": closure.summary,
    }


class CompleteSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class RejectSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500)


def _filter_status(queryset, params):
    wanted = params.get("status")
    if wanted in dict(AccountClosureRequest.STATUS_CHOICES):
        queryset = queryset.filter(status=wanted)
    return queryset


class HospitalClosureBase(OrganizationScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsHospitalAdmin]

    def closures(self):
        # A platform admin never reaches this (IsHospitalAdmin); the explicit
        # organization filter keeps it to the caller's hospital even so.
        return self.scope_to_organization(
            AccountClosureRequest.objects.filter(organization_id=self.request.user.organization_id)
        ).select_related("user", "decided_by")

    def patients_for(self, closures) -> dict:
        user_ids = [c.user_id for c in closures]
        rows = Patient.objects.filter(user_id__in=user_ids, organization_id=self.request.user.organization_id)
        return {p.user_id: p for p in rows}

    def find(self, closure_id):
        pk = as_uuid(closure_id)
        return self.closures().filter(pk=pk).first() if pk else None


class AccountClosureListView(HospitalClosureBase):
    @extend_schema(tags=["account-closures"], parameters=[STATUS_FILTER], responses=StaffClosureDoc(many=True))
    def get(self, request):
        queryset = _filter_status(self.closures(), request.query_params).order_by("-created_at", "id")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        patients = self.patients_for(page)
        return paginator.get_paginated_response([staff_closure_payload(c, patients=patients) for c in page])


class AccountClosureDetailView(HospitalClosureBase):
    @extend_schema(tags=["account-closures"], responses={200: StaffClosureDoc, 404: ErrorDoc})
    def get(self, request, closure_id):
        closure = self.find(closure_id)
        if closure is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(staff_closure_payload(closure, patients=self.patients_for([closure])))


class AccountClosureCompleteView(HospitalClosureBase):
    @extend_schema(
        tags=["account-closures"],
        request=CompleteSerializer,
        responses={200: StaffClosureDoc, 404: ErrorDoc, 409: ErrorDoc},
    )
    def post(self, request, closure_id):
        closure = self.find(closure_id)
        if closure is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = CompleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        patients = self.patients_for([closure])
        try:
            closure = closure_service.complete_closure(
                closure.pk,
                by=request.user,
                note=serializer.validated_data["note"],
                request=request,
                expected_organization_id=closure.organization_id,
            )
        except closure_service.ClosureError as exc:
            return _error(exc)
        return Response(staff_closure_payload(closure, patients=patients))


class AccountClosureRejectView(HospitalClosureBase):
    @extend_schema(
        tags=["account-closures"],
        request=RejectSerializer,
        responses={200: StaffClosureDoc, 404: ErrorDoc, 409: ErrorDoc},
    )
    def post(self, request, closure_id):
        closure = self.find(closure_id)
        if closure is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = RejectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            closure = closure_service.reject_closure(
                closure.pk,
                by=request.user,
                reason=serializer.validated_data["reason"],
                request=request,
                expected_organization_id=closure.organization_id,
            )
        except closure_service.ClosureError as exc:
            return _error(exc)
        return Response(staff_closure_payload(closure, patients=self.patients_for([closure])))


class ConsoleClosureBase(PlatformConsoleView):
    """Only requests with no hospital: a woman no hospital ever had."""

    def closures(self):
        return AccountClosureRequest.objects.filter(organization__isnull=True).select_related("user", "decided_by")

    def find(self, closure_id):
        pk = as_uuid(closure_id)
        return self.closures().filter(pk=pk).first() if pk else None

    def record(self, closure, action: str, *, note: str = ""):
        platform_audit.record(
            actor=self.request.user,
            action=action,
            target_type=PlatformAuditLog.TARGET_USER,
            target_id=closure.user_id,
            target_label=f"account closure {closure.pk}",
            note=note,
            metadata={"closure_id": str(closure.pk), "summary": closure.summary},
            request=self.request,
        )


class ConsoleAccountClosureListView(ConsoleClosureBase):
    @extend_schema(tags=["platform-admin"], parameters=[STATUS_FILTER], responses=StaffClosureDoc(many=True))
    def get(self, request):
        queryset = _filter_status(self.closures(), request.query_params).order_by("-created_at", "id")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([staff_closure_payload(c) for c in page])


class ConsoleAccountClosureDetailView(ConsoleClosureBase):
    @extend_schema(tags=["platform-admin"], responses={200: StaffClosureDoc, 404: ErrorDoc})
    def get(self, request, closure_id):
        closure = self.find(closure_id)
        if closure is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(staff_closure_payload(closure))


class ConsoleAccountClosureCompleteView(ConsoleClosureBase):
    @extend_schema(
        tags=["platform-admin"],
        request=CompleteSerializer,
        responses={200: StaffClosureDoc, 404: ErrorDoc, 409: ErrorDoc},
    )
    def post(self, request, closure_id):
        closure = self.find(closure_id)
        if closure is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = CompleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        note = serializer.validated_data["note"]
        try:
            closure = closure_service.complete_closure(
                closure.pk, by=request.user, note=note, request=request, expected_organization_id=None
            )
        except closure_service.ClosureError as exc:
            return _error(exc)
        self.record(closure, "user.account_closure.complete", note=note)
        return Response(staff_closure_payload(closure))


class ConsoleAccountClosureRejectView(ConsoleClosureBase):
    @extend_schema(
        tags=["platform-admin"],
        request=RejectSerializer,
        responses={200: StaffClosureDoc, 404: ErrorDoc, 409: ErrorDoc},
    )
    def post(self, request, closure_id):
        closure = self.find(closure_id)
        if closure is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = RejectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data["reason"]
        try:
            closure = closure_service.reject_closure(
                closure.pk, by=request.user, reason=reason, request=request, expected_organization_id=None
            )
        except closure_service.ClosureError as exc:
            return _error(exc)
        self.record(closure, "user.account_closure.reject", note=reason)
        return Response(staff_closure_payload(closure))
