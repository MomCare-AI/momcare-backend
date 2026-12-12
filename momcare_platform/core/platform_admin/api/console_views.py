"""The platform-admin console API (Phase 9).

Follows the frontend contract (``momcare_web/docs/super-admin-dashboard-plan.md``
section 4, and the rules in ``platformAdminRepository.ts``).

**Tenancy.** Cross-tenant by design: every view here runs inside
``bypass_rls()`` (``PlatformConsoleView.dispatch``), the sanctioned path Django
admin and ``escalate_alerts`` already use, and is gated ``IsAuthenticated +
IsPlatformAdmin`` -- every hospital role and patients get 403, anonymous 401.
Nothing here is reachable with a hospital token, so there is no tenant to
scope to; what keeps it safe is the role check plus the rule below.

**No clinical data.** Responses carry organisation, account and decision data
and bare counts only (see ``console_serializers``). Patient, pregnancy,
reading, risk, alert and document contents are never serialised here.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from django.apps import apps
from django.conf import settings
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination, StableOrderingFilter
from momcare_platform.core.common.permissions import IsPlatformAdmin
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.locations.models import Location
from momcare_platform.core.organization import review
from momcare_platform.core.organization.api.views import license_image_payload
from momcare_platform.core.organization.models import Organization, OrganizationDeactivationRequest
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.platform_admin import services
from momcare_platform.core.platform_admin.api.console_serializers import (
    AccountDetailSerializer,
    AccountSerializer,
    ActivitySerializer,
    DeactivationRequestSerializer,
    DecisionInputSerializer,
    DecisionSerializer,
    DirectoryRowSerializer,
    HospitalDetailSerializer,
    HospitalListSerializer,
    ReasonInputSerializer,
)
from momcare_platform.core.platform_admin.health import system_health
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.staff.models import Staff
from momcare_platform.core.users.models import AuthSession, TOTPDevice, User

HOSPITAL_NOT_FOUND = {"detail": "Hospital not found."}
REQUEST_NOT_FOUND = {"detail": "Deactivation request not found."}
USER_NOT_FOUND = {"detail": "Account not found."}


def as_uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError, TypeError, AttributeError:
        return None


def truthy(value: str | None) -> bool | None:
    if value is None or value == "":
        return None
    return value.strip().lower() in ("1", "true", "yes")


class PlatformConsoleView(APIView):
    """Base for every console endpoint: platform admin only, cross-tenant.

    The whole dispatch (authentication, the permission check, the handler)
    runs in one ``bypass_rls()`` block, which restores the previous setting
    when it ends -- so nothing after this view in the same transaction keeps
    the bypass. A non-platform caller is refused by the permission check
    before the handler (the only code that reads data) runs."""

    permission_classes = [IsAuthenticated, IsPlatformAdmin]
    ordering_fields: tuple[str, ...] = ()
    ordering: tuple[str, ...] = ()

    def dispatch(self, request, *args, **kwargs):
        with bypass_rls():
            return super().dispatch(request, *args, **kwargs)

    def paginate(self, queryset, serializer_class, **kwargs) -> Response:
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, self.request, view=self)
        return paginator.get_paginated_response(serializer_class(page, many=True, **kwargs).data)

    def order(self, queryset):
        return StableOrderingFilter().filter_queryset(self.request, queryset, self)


def _hospitals():
    return Organization.objects.select_related("owner", "reviewed_by", "license_document")


def _filter_hospitals(queryset, params):
    status_param = (params.get("status") or "").strip()
    if status_param:
        statuses = [s for s in status_param.split(",") if s in dict(Organization.STATUS_CHOICES)]
        queryset = queryset.filter(status__in=statuses)
    is_active = truthy(params.get("is_active"))
    if is_active is not None:
        queryset = queryset.filter(is_active=is_active)
    country = (params.get("country_code") or "").strip().upper()
    if country:
        queryset = queryset.filter(country_code=country)
    search = (params.get("search") or "").strip()
    if search:
        queryset = queryset.filter(
            Q(name__icontains=search)
            | Q(email__icontains=search)
            | Q(license_number__icontains=search)
            | Q(owner__email__icontains=search)
            | Q(city__icontains=search)
        )
    return queryset


# ── Hospitals (review) ───────────────────────────────────────────────────────


class HospitalListView(PlatformConsoleView):
    """``GET /api/platform-admin/hospitals/`` -- every hospital, any status.
    ``?status=pending[,approved...]``, ``?search=`` (name, email, licence no.,
    owner email, city), ``?is_active=``, ``?country_code=``, ``?ordering=``."""

    ordering_fields = ("name", "created_at", "status", "reviewed_at", "city")
    ordering = ("-created_at",)

    def get(self, request):
        queryset = self.order(_filter_hospitals(_hospitals(), request.query_params))
        return self.paginate(queryset, HospitalListSerializer)


class HospitalDetailView(PlatformConsoleView):
    """``GET /api/platform-admin/hospitals/{id}/`` -- the review page."""

    def get(self, request, organization_id):
        org = get_hospital(organization_id)
        if org is None:
            return Response(HOSPITAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(HospitalDetailSerializer(org).data)


def get_hospital(organization_id) -> Organization | None:
    pk = as_uuid(organization_id)
    return _hospitals().filter(pk=pk).first() if pk else None


class HospitalDecisionView(PlatformConsoleView):
    """``POST .../hospitals/{id}/approve|reject|suspend|reactivate/`` with ``{note}``.

    400 with ``code`` ``invalid_transition`` (not allowed from the current
    status), ``reason_required`` (reject/suspend without a note) or
    ``note_too_long``. On success: the hospital's review page, plus the
    ``decision`` just recorded (new status, who, when, email outcome)."""

    decision_action: str = ""

    def post(self, request, organization_id):
        org = get_hospital(organization_id)
        if org is None:
            return Response(HOSPITAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = DecisionInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            decision = services.decide_hospital(
                org, self.decision_action, by=request.user, note=body.validated_data["note"], request=request
            )
        except review.ReviewRefused as exc:
            return Response(
                {"detail": str(exc), "code": exc.code, "status": org.status},
                status=status.HTTP_400_BAD_REQUEST,
            )
        org = get_hospital(org.pk)
        return Response(
            {
                **HospitalDetailSerializer(org).data,
                "decision": DecisionSerializer(decision).data,
                "email_sent": decision.email_status in ("sent", "queued"),
                "email_status": decision.email_status,
            }
        )


class HospitalLicenseImageView(PlatformConsoleView):
    """``GET /api/platform-admin/hospitals/{id}/license-image/`` -- a fresh
    signed link to the licence scan (5 minutes), or ``link: null``. The mint is
    written to the AuditLog, like every document link."""

    def get(self, request, organization_id):
        org = get_hospital(organization_id)
        if org is None:
            return Response(HOSPITAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(license_image_payload(org, request))


# ── Applications inbox (hospitals now; NGOs in Phase 10A) ────────────────────


class ApplicationListView(PlatformConsoleView):
    """``GET /api/platform-admin/applications/`` -- the unified inbox the
    frontend's Applications page reads: one row shape for every kind of
    organisation. ``?type=all|hospital|ngo``, ``?group=pending|approved|
    rejected|suspended``, ``?search=``, ``?ordering=`` (``submitted_at``,
    ``name``, ``reviewed_at``; ``-`` for descending; newest first by default).

    Phase 10A merged NGO applications in (their own model): an NGO that is
    pending *or* under review is in the ``pending`` group, a verified one in
    ``approved``, as the frontend's ``NGO_GROUP`` maps them. Two tables, so the
    rows are merged and sorted here before paging (an inbox, not a feed)."""

    def get(self, request):
        from momcare_platform.core.ngo.api.console_views import filter_ngos  # noqa: PLC0415
        from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

        params = request.query_params
        kind = (params.get("type") or "all").strip().lower()
        group = (params.get("group") or "").strip()
        search = (params.get("search") or "").strip()
        rows: list[dict] = []
        if kind in ("all", "hospital"):
            queryset = _hospitals()
            if group in dict(Organization.STATUS_CHOICES):
                queryset = queryset.filter(status=group)
            if search:
                queryset = _filter_hospitals(queryset, {"search": search})
            rows += [application_row(org) for org in queryset]
        if kind in ("all", "ngo"):
            ngos = Ngo.objects.select_related("admin1", "admin2")
            if group in NGO_GROUP_STATUSES:
                ngos = ngos.filter(status__in=NGO_GROUP_STATUSES[group])
            if search:
                ngos = filter_ngos(ngos, {"search": search})
            rows += [ngo_application_row(ngo) for ngo in ngos]
        ordering = (params.get("ordering") or "-submitted_at").strip()
        key = ordering.lstrip("-")
        if key not in ("submitted_at", "name", "reviewed_at"):
            key, ordering = "submitted_at", "-submitted_at"
        far_past = datetime(1970, 1, 1, tzinfo=UTC)
        rows.sort(
            key=lambda r: (r[key] or far_past) if key != "name" else r["name"].lower(),
            reverse=ordering.startswith("-"),
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        return paginator.get_paginated_response(page)


# The frontend's NGO_GROUP: inbox group -> NGO statuses.
NGO_GROUP_STATUSES = {
    "pending": ("pending", "under_review"),
    "approved": ("verified",),
    "rejected": ("rejected",),
    "suspended": ("suspended",),
}


def application_row(org: Organization) -> dict:
    location = ", ".join(part for part in (org.city, org.state) if part)
    return {
        "key": f"hospital:{org.pk}",
        "type": "hospital",
        "id": str(org.pk),
        "name": org.name,
        "location": location,
        "identifier": org.license_number,
        "submitted_at": org.created_at,
        "reviewed_at": org.reviewed_at,
        "status": org.status,
        "status_label": org.get_status_display(),
        "group": org.status,
    }


def ngo_application_row(ngo) -> dict:
    location = ", ".join(a.name for a in (ngo.admin2, ngo.admin1) if a is not None)
    group = next(g for g, statuses in NGO_GROUP_STATUSES.items() if ngo.status in statuses)
    return {
        "key": f"ngo:{ngo.pk}",
        "type": "ngo",
        "id": str(ngo.pk),
        "name": ngo.name,
        "location": location,
        "identifier": ngo.registration_number,
        "submitted_at": ngo.created_at,
        "reviewed_at": ngo.reviewed_at,
        "status": ngo.status,
        "status_label": ngo.get_status_display(),
        "group": group,
    }


# ── Organisations directory ─────────────────────────────────────────────────


def _count(model, path: str, **filters):
    rows = (
        model.objects.filter(**{path: OuterRef("pk")}, **filters)
        .order_by()
        .values(path)
        .annotate(n=Count("pk"))
        .values("n")
    )
    return Coalesce(Subquery(rows, output_field=IntegerField()), Value(0))


class OrganizationDirectoryView(PlatformConsoleView):
    """``GET /api/platform-admin/organizations/`` -- organisations that went
    through review and are (or were) live: approved and suspended. Each row
    carries counts of locations, staff and patients (integers only).
    ``?status=approved|suspended``, ``?is_active=``, ``?search=``, ``?ordering=``
    (also ``location_total``, ``staff_total``, ``patient_total``)."""

    ordering_fields = (
        "name",
        "created_at",
        "reviewed_at",
        "status",
        "location_total",
        "staff_total",
        "patient_total",
    )
    ordering = ("name",)

    def get(self, request):
        queryset = _hospitals().filter(status__in=[Organization.STATUS_APPROVED, Organization.STATUS_SUSPENDED])
        queryset = _filter_hospitals(queryset, request.query_params).annotate(
            # Not the model's own *_count properties' names: an annotation
            # cannot be assigned over a property.
            location_total=_count(Location, "organization", is_active=True),
            staff_total=_count(Staff, "user__organization", is_active=True),
            patient_total=_count(Patient, "location__organization", is_active=True),
        )
        return self.paginate(self.order(queryset), DirectoryRowSerializer)


# ── Deactivation requests ────────────────────────────────────────────────────


def _deactivation_requests():
    return OrganizationDeactivationRequest.objects.select_related("organization", "requested_by", "reviewed_by")


def get_deactivation_request(request_id):
    pk = as_uuid(request_id)
    return _deactivation_requests().filter(pk=pk).first() if pk else None


class DeactivationRequestListView(PlatformConsoleView):
    """``GET /api/platform-admin/deactivation-requests/`` -- ``?status=pending|
    approved|dismissed``, ``?organization=<id>``, ``?search=`` (hospital name,
    reason). Pending first by default, then newest."""

    ordering_fields = ("created_at", "reviewed_at", "status")
    ordering = ("status", "-created_at")

    def get(self, request):
        queryset = _deactivation_requests()
        params = request.query_params
        if params.get("status") in dict(OrganizationDeactivationRequest.STATUS_CHOICES):
            queryset = queryset.filter(status=params["status"])
        organization = as_uuid(params.get("organization"))
        if organization:
            queryset = queryset.filter(organization_id=organization)
        search = (params.get("search") or "").strip()
        if search:
            queryset = queryset.filter(Q(organization__name__icontains=search) | Q(reason__icontains=search))
        return self.paginate(self.order(queryset), DeactivationRequestSerializer)


class DeactivationRequestDetailView(PlatformConsoleView):
    def get(self, request, request_id):
        row = get_deactivation_request(request_id)
        if row is None:
            return Response(REQUEST_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(DeactivationRequestSerializer(row).data)


class DeactivationRequestDecisionView(PlatformConsoleView):
    """``POST .../deactivation-requests/{id}/approve|dismiss/`` with ``{note}``.
    Approving deactivates the hospital at once (nobody there can sign in).
    400 ``already_decided`` for a request that is no longer pending."""

    approve: bool = False

    def post(self, request, request_id):
        row = get_deactivation_request(request_id)
        if row is None:
            return Response(REQUEST_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = DecisionInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            services.decide_deactivation_request(
                row, self.approve, by=request.user, note=body.validated_data["note"], request=request
            )
        except services.DeactivationDecisionRefused as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=status.HTTP_400_BAD_REQUEST)
        return Response(DeactivationRequestSerializer(get_deactivation_request(row.pk)).data)


# ── Activity log ─────────────────────────────────────────────────────────────


def _parse_moment(value: str | None, *, end: bool = False) -> datetime | None:
    if not value:
        return None
    # Well formed but impossible (2026-02-30) raises: ignored like any unreadable value, never a 500.
    try:
        # A bare date first: Django 6's parse_datetime reads "2026-12-11" as its
        # midnight, so ``until=<a day>`` silently left that whole day out.
        day = parse_date(value)
        moment = parse_datetime(value) if day is None else None
    except ValueError:
        return None
    if moment is None:
        if day is None:
            return None
        if not 1900 <= day.year <= 2100:  # 9999-12-31 + 1 day overflowed (a 500 on the log and its export)
            return None
        moment = datetime.combine(day, datetime.min.time())
        if end:
            moment += timedelta(days=1)
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment, timezone.get_default_timezone())
    return moment


class ActivityListView(PlatformConsoleView):
    """``GET /api/platform-admin/activity/`` -- every platform-admin action,
    newest first. Filters: ``?action=hospital.approve`` (or a prefix:
    ``?action=hospital``), ``?target_type=organization|deactivation_request|
    user|platform``, ``?organization=<id>``, ``?actor=<user id>``,
    ``?target_id=``, ``?since=``/``?until=`` (date or ISO datetime),
    ``?search=`` (target, note, actor email)."""

    def get(self, request):
        return self.paginate(self.filtered(request).order_by("-created_at", "-id"), ActivitySerializer)

    def filtered(self, request):
        """The filtered log (Phase 23: shared with the CSV export)."""
        params = request.query_params
        queryset = PlatformAuditLog.objects.select_related("actor", "organization")
        action = (params.get("action") or "").strip()
        if action:
            queryset = queryset.filter(Q(action=action) | Q(action__startswith=f"{action}."))
        if params.get("target_type") in dict(PlatformAuditLog.TARGET_CHOICES):
            queryset = queryset.filter(target_type=params["target_type"])
        organization = as_uuid(params.get("organization"))
        if organization:
            queryset = queryset.filter(organization_id=organization)
        actor = as_uuid(params.get("actor"))
        if actor:
            queryset = queryset.filter(actor_id=actor)
        if params.get("target_id"):
            queryset = queryset.filter(target_id=params["target_id"].strip())
        since = _parse_moment(params.get("since"))
        if since:
            queryset = queryset.filter(created_at__gte=since)
        until = _parse_moment(params.get("until"), end=True)
        if until:
            queryset = queryset.filter(created_at__lt=until)
        search = (params.get("search") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(target_label__icontains=search) | Q(note__icontains=search) | Q(actor_email__icontains=search)
            )
        return queryset


# ── Overview ─────────────────────────────────────────────────────────────────


def _months_back(now: datetime, months: int) -> datetime:
    year, month = now.year, now.month - (months - 1)
    while month <= 0:
        month += 12
        year -= 1
    return now.replace(year=year, month=month, day=1, hour=0, minute=0, second=0, microsecond=0)


class OverviewView(PlatformConsoleView):
    """``GET /api/platform-admin/overview/`` -- platform figures, aggregates only.

    "Today" is the UTC day (the platform spans time zones; one fixed boundary
    keeps the figure comparable day to day). ``readings_today`` counts readings
    received since 00:00 UTC; ``alerts_today`` alerts raised since then.
    ``ngos`` counts NGO applications by status (Phase 10A); ``pending_applications``
    stays hospitals only, ``pending_ngo_applications`` is pending + under review."""

    def get(self, request):
        now = timezone.now()
        start_of_day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        by_status = dict(Organization.objects.values_list("status").annotate(n=Count("pk")).order_by())
        hospitals = {code: by_status.get(code, 0) for code, _ in Organization.STATUS_CHOICES}
        hospitals["total"] = sum(by_status.values())
        hospitals["deactivated"] = Organization.objects.filter(is_active=False).count()

        since = _months_back(now, 12)
        monthly = {
            row["month"].strftime("%Y-%m"): row
            for row in Organization.objects.filter(created_at__gte=since)
            .annotate(month=TruncMonth("created_at", tzinfo=UTC))
            .values("month")
            .annotate(
                registered=Count("pk"),
                approved=Count("pk", filter=Q(status=Organization.STATUS_APPROVED)),
            )
            .order_by("month")
        }
        growth = []
        cursor = since
        for _ in range(12):
            key = cursor.strftime("%Y-%m")
            row: dict = dict(monthly.get(key) or {})
            growth.append(
                {
                    "month": key,
                    "hospitals_registered": row.get("registered", 0),
                    "now_approved": row.get("approved", 0),
                }
            )
            cursor = (cursor + timedelta(days=32)).replace(day=1)

        from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

        ngo_by_status = dict(Ngo.objects.values_list("status").annotate(n=Count("pk")).order_by())
        ngo_counts = {code: ngo_by_status.get(code, 0) for code, _ in Ngo.STATUS_CHOICES}
        ngo_counts["total"] = sum(ngo_by_status.values())
        recent = [application_row(org) for org in _hospitals().order_by("-created_at", "-id")[:5]]
        recent += [ngo_application_row(n) for n in Ngo.objects.select_related("admin1", "admin2")[:5]]
        recent.sort(key=lambda r: r["submitted_at"], reverse=True)

        vital_reading = apps.get_model("monitoring", "VitalReading")
        alert = apps.get_model("alerts", "Alert")
        users = User.objects.all()
        role_counts = dict(users.filter(is_active=True).values_list("role__code").annotate(n=Count("pk")).order_by())
        body = {
            "generated_at": now,
            "day_boundary": "UTC",
            "hospitals": hospitals,
            "pending_applications": hospitals.get(Organization.STATUS_PENDING, 0),
            "pending_deactivation_requests": OrganizationDeactivationRequest.objects.filter(
                status=OrganizationDeactivationRequest.STATUS_PENDING
            ).count(),
            "ngos": ngo_counts,
            "pending_ngo_applications": ngo_counts["pending"] + ngo_counts["under_review"],
            "growth": growth,
            "activity": {
                "active_patients": Patient.objects.filter(is_active=True).count(),
                "readings_today": vital_reading.objects.filter(created_at__gte=start_of_day).count(),
                "alerts_today": alert.objects.filter(raised_at__gte=start_of_day).count(),
                "open_alerts": alert.objects.exclude(status=alert.STATUS_RESOLVED).count(),
            },
            "accounts": {
                "total": users.count(),
                "active": users.filter(is_active=True).count(),
                "active_by_role": {code or "none": n for code, n in role_counts.items()},
            },
            "recent_applications": recent[:5],
            "recent_activity": ActivitySerializer(
                PlatformAuditLog.objects.select_related("actor", "organization").order_by("-created_at", "-id")[:5],
                many=True,
            ).data,
        }
        return Response(body)


# ── User governance ──────────────────────────────────────────────────────────


def _accounts():
    return User.objects.select_related("role", "organization")


def get_account(user_id):
    pk = as_uuid(user_id)
    return _accounts().filter(pk=pk).first() if pk else None


class AccountListView(PlatformConsoleView):
    """``GET /api/platform-admin/users/`` -- search accounts across every
    tenant; identity fields only. ``?search=`` (name, email), ``?role=``,
    ``?organization=<id>``, ``?is_active=``, ``?ordering=`` (email,
    last_name, last_login, created_at)."""

    ordering_fields = ("email", "last_name", "last_login", "created_at")
    ordering = ("email",)

    def get(self, request):
        params = request.query_params
        queryset = _accounts()
        search = (params.get("search") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(email__icontains=search) | Q(first_name__icontains=search) | Q(last_name__icontains=search)
            )
        if params.get("role"):
            queryset = queryset.filter(role__code=params["role"].strip())
        organization = as_uuid(params.get("organization"))
        if organization:
            queryset = queryset.filter(organization_id=organization)
        is_active = truthy(params.get("is_active"))
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active)
        return self.paginate(self.order(queryset), AccountSerializer)


def account_detail(user) -> dict:
    user.active_sessions = AuthSession.objects.filter(
        user=user, revoked_at__isnull=True, expires_at__gt=timezone.now()
    ).count()
    user.mfa_enabled = TOTPDevice.objects.filter(user=user, confirmed_at__isnull=False).exists()
    return AccountDetailSerializer(user).data


class AccountDetailView(PlatformConsoleView):
    def get(self, request, user_id):
        user = get_account(user_id)
        if user is None:
            return Response(USER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(account_detail(user))


class AccountActionView(PlatformConsoleView):
    """``POST .../users/{id}/suspend|reactivate|force-password-reset|revoke-sessions/``.

    ``suspend`` needs ``{reason}``; the others take an optional ``{reason}``
    (kept as the audit note). Refused with 403 ``own_account`` /
    ``protected_account`` for your own account or any platform admin, and 400
    for a state that does not fit (``already_suspended``, ``not_suspended``,
    ``reason_required``, ``account_suspended``)."""

    decision_action: str = ""

    def post(self, request, user_id):
        user = get_account(user_id)
        if user is None:
            return Response(USER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = ReasonInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        reason = body.validated_data["reason"]
        extra: dict = {}
        try:
            if self.decision_action == "suspend":
                extra["sessions_ended"] = services.suspend_user(user, by=request.user, reason=reason, request=request)
            elif self.decision_action == "reactivate":
                services.reactivate_user(user, by=request.user, note=reason, request=request)
            elif self.decision_action == "force-password-reset":
                extra.update(services.force_password_reset(user, by=request.user, note=reason, request=request))
            elif self.decision_action == "revoke-sessions":
                extra["sessions_ended"] = services.revoke_user_sessions(
                    user, by=request.user, note=reason, request=request
                )
        except services.GovernanceRefused as exc:
            code = status.HTTP_403_FORBIDDEN if exc.code in ("own_account", "protected_account") else 400
            return Response({"detail": str(exc), "code": exc.code}, status=code)
        user.refresh_from_db()
        return Response({**account_detail(user), **extra})


# ── System health ────────────────────────────────────────────────────────────


class SystemHealthView(PlatformConsoleView):
    """``GET /api/platform-admin/system-health/`` -- see ``platform_admin/health.py``."""

    def get(self, request):
        return Response(system_health())


class PlatformSettingsView(PlatformConsoleView):
    """``GET /api/platform-admin/settings/`` -- read-only switches the console's
    Settings screen shows (each is an environment variable, see DEPLOY.md)."""

    def get(self, request):
        return Response(
            {
                "platform_admin_mfa_required": settings.MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED,
                "alert_emails_enabled": settings.MOMCARE_ALERT_EMAILS_ENABLED,
                "strict_onboarding": settings.MOMCARE_STRICT_ONBOARDING,
                "default_confidence_threshold": str(settings.MOMCARE_DEFAULT_CONFIDENCE_THRESHOLD),
                "background_jobs": "queued" if settings.BACKGROUND_JOBS_ENABLED else "inline",
                "media_storage": settings.MOMCARE_MEDIA_STORAGE,
            }
        )
