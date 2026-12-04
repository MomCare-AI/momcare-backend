"""Phase 23 console screens: AI usage (A3), the security centre and the admin
IP allow-list (A6), compliance and retention (A8). Platform admin only,
through ``PlatformConsoleView`` (the bypass, ``IsPlatformAdmin`` -- which also
applies the IP allow-list). Aggregates, organisation and account data only:
never a prompt, an answer, an email address on the dashboards, or anything
clinical.

- ``GET  /api/platform-admin/ai-usage/?from=&to=&organization=&feature=&model=&group_by=``
- ``GET  /api/platform-admin/security/overview/``
- ``GET  /api/platform-admin/security/auth-events/?kind=&from=&to=&user=``
- ``GET|POST /api/platform-admin/security/ip-rules/``, ``GET|PATCH .../ip-rules/{id}/``
- ``GET  /api/platform-admin/activity/export/`` (same filters as the activity list)
- ``GET  /api/platform-admin/compliance/consents/?organization=``
- ``GET  /api/platform-admin/retention/``, ``PUT .../retention/{key}/``
"""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.response import Response

from momcare_platform.core.common import retention
from momcare_platform.core.media import links
from momcare_platform.core.platform_admin import compliance, dashboards, ip_rules, services
from momcare_platform.core.platform_admin.api.console_views import (
    ActivityListView,
    PlatformConsoleView,
    as_uuid,
)
from momcare_platform.core.platform_admin.models import PlatformAdminIpRule
from momcare_platform.core.users.models import AuthEvent

IP_RULE_NOT_FOUND = {"detail": "IP rule not found."}


def _dashboard_error(exc: dashboards.DashboardError) -> Response:
    return Response({exc.field: [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)


class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if hasattr(data, "keys"):
            unknown = sorted(set(data) - set(self.fields))
            if unknown:
                raise serializers.ValidationError({key: ["Unknown field."] for key in unknown})
        return super().to_internal_value(data)


# ── AI cost and usage (A3) ───────────────────────────────────────────────────


class AIUsageView(PlatformConsoleView):
    def get(self, request):
        params = request.query_params
        try:
            window = dashboards.resolve_window(params.get("from"), params.get("to"))
            organization = params.get("organization") or None
            if organization and organization != "platform":
                organization = as_uuid(organization)
                if organization is None:
                    raise dashboards.DashboardError("organization", "A hospital id, or 'platform'.")
            body = dashboards.ai_usage(
                window,
                organization_id=organization,
                feature=(params.get("feature") or "").strip(),
                model=(params.get("model") or "").strip(),
                group_by=(params.get("group_by") or "day").strip(),
            )
        except dashboards.DashboardError as exc:
            return _dashboard_error(exc)
        return Response(body)


# ── The security centre (A6) ─────────────────────────────────────────────────


class SecurityOverviewView(PlatformConsoleView):
    def get(self, request):
        return Response(dashboards.security_overview(request=request))


def auth_event_row(event: AuthEvent) -> dict:
    # Never the email hash or a full address: the kind, the account (by id),
    # its role and portal then, web or mobile, the network prefix, the reason code.
    return {
        "id": str(event.pk),
        "kind": event.kind,
        "kind_label": event.get_kind_display(),
        "user_id": str(event.user_id) if event.user_id else None,
        "role": event.role,
        "portal": event.portal,
        "client_type": event.client_type,
        "ip_prefix": event.ip_prefix,
        "reason": event.reason,
        "created_at": event.created_at,
    }


class AuthEventListView(PlatformConsoleView):
    def get(self, request):
        params = request.query_params
        try:
            window = dashboards.resolve_window(params.get("from"), params.get("to"))
        except dashboards.DashboardError as exc:
            return _dashboard_error(exc)
        events = AuthEvent.objects.filter(created_at__gte=window.since, created_at__lt=window.until)
        kind = (params.get("kind") or "").strip()
        if kind:
            kinds = [k for k in kind.split(",") if k in dict(AuthEvent.KIND_CHOICES)]
            events = events.filter(kind__in=kinds)
        if params.get("user"):
            user = as_uuid(params["user"])
            events = events.filter(user_id=user) if user else events.none()
        paginator = self._paginator()
        page = paginator.paginate_queryset(events.order_by("-created_at", "-id"), request, view=self)
        response = paginator.get_paginated_response([auth_event_row(event) for event in page])
        response.data["period"] = window.as_dict()
        return response

    def _paginator(self):
        from momcare_platform.core.common.pagination import DefaultPagination  # noqa: PLC0415

        return DefaultPagination()


# ── The admin IP allow-list ──────────────────────────────────────────────────


class IpRuleInputSerializer(StrictSerializer):
    cidr = serializers.CharField(max_length=50)
    label = serializers.CharField(max_length=100)
    is_active = serializers.BooleanField(default=True)
    confirm_lockout = serializers.BooleanField(default=False)

    def validate_cidr(self, value):
        try:
            return ip_rules.parse_cidr(value)
        except ValueError:
            raise serializers.ValidationError(
                "A network in CIDR notation with its host bits zero, e.g. 203.0.113.0/24 or 2001:db8::/48."
            ) from None


def ip_rule_payload(rule: PlatformAdminIpRule) -> dict:
    return {
        "id": str(rule.pk),
        "cidr": rule.cidr,
        "label": rule.label,
        "is_active": rule.is_active,
        "created_by": getattr(rule.created_by, "email", None),
        "updated_by": getattr(rule.updated_by, "email", None),
        "created_at": rule.created_at,
        "updated_at": rule.updated_at,
    }


def _ip_refused(exc: services.IpRuleRefused) -> Response:
    return Response({"detail": str(exc), "code": exc.code, **exc.extra}, status=exc.status)


class IpRuleListView(PlatformConsoleView):
    def get(self, request):
        rules = PlatformAdminIpRule.objects.select_related("created_by", "updated_by").order_by(
            "-is_active", "label", "pk"
        )
        return Response(
            {
                "count": rules.count(),
                "results": [ip_rule_payload(rule) for rule in rules],
                "status": ip_rules.status_for(request),
            }
        )

    def post(self, request):
        body = IpRuleInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        try:
            rule = services.save_ip_rule(
                None,
                data={"network": data["cidr"], "label": data["label"], "is_active": data["is_active"]},
                by=request.user,
                confirm_lockout=data["confirm_lockout"],
                request=request,
            )
        except services.IpRuleRefused as exc:
            return _ip_refused(exc)
        rule = PlatformAdminIpRule.objects.select_related("created_by", "updated_by").get(pk=rule.pk)
        return Response({**ip_rule_payload(rule), "status": ip_rules.status_for(request)}, status=201)


class IpRuleDetailView(PlatformConsoleView):
    def _rule(self, rule_id):
        pk = as_uuid(rule_id)
        if pk is None:
            return None
        return PlatformAdminIpRule.objects.select_related("created_by", "updated_by").filter(pk=pk).first()

    def get(self, request, rule_id):
        rule = self._rule(rule_id)
        if rule is None:
            return Response(IP_RULE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(ip_rule_payload(rule))

    def patch(self, request, rule_id):
        rule = self._rule(rule_id)
        if rule is None:
            return Response(IP_RULE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = IpRuleInputSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        data = dict(body.validated_data)
        confirm = data.pop("confirm_lockout", False)
        if "cidr" in data:
            data["network"] = data.pop("cidr")
        try:
            rule = services.save_ip_rule(rule, data=data, by=request.user, confirm_lockout=confirm, request=request)
        except services.IpRuleRefused as exc:
            return _ip_refused(exc)
        rule = self._rule(rule.pk)
        return Response({**ip_rule_payload(rule), "status": ip_rules.status_for(request)})


# ── Compliance (A8) ──────────────────────────────────────────────────────────


class ActivityExportView(ActivityListView):
    """The activity list's filters, as a CSV file behind a signed link. The
    export itself is audited (``activity.exported``)."""

    def get(self, request):
        from momcare_platform.core.platform_admin import audit  # noqa: PLC0415
        from momcare_platform.core.platform_admin.models import PlatformAuditLog  # noqa: PLC0415

        queryset = self.filtered(request)
        filters = {
            key: request.query_params[key]
            for key in ("action", "target_type", "organization", "actor", "target_id", "since", "until", "search")
            if request.query_params.get(key)
        }
        asset, rows, truncated = compliance.export_activity(queryset, by=request.user, filters=filters)
        audit.record(
            actor=request.user,
            action="activity.exported",
            target_type=PlatformAuditLog.TARGET_PLATFORM,
            target_label="Platform activity log",
            metadata={"rows": rows, "truncated": truncated, "filters": filters},
            request=request,
        )
        return Response(
            {
                "rows": rows,
                "truncated": truncated,
                "file_expires_at": asset.expires_at,
                "download": links.mint_link(asset, request=request),
            }
        )


class ConsentComplianceView(PlatformConsoleView):
    def get(self, request):
        organization = request.query_params.get("organization")
        organization_id = None
        if organization:
            organization_id = as_uuid(organization)
            if organization_id is None:
                return Response({"organization": ["A hospital id."]}, status=status.HTTP_400_BAD_REQUEST)
        return Response(compliance.consent_counts(organization_id=organization_id))


class RetentionInputSerializer(StrictSerializer):
    value = serializers.IntegerField(min_value=1, allow_null=True)
    reason = serializers.CharField(max_length=500)


class RetentionListView(PlatformConsoleView):
    def get(self, request):
        return Response(
            {
                "results": retention.rows(),
                "notes": [
                    "Fixed rules come from a clinical, legal or privacy decision and are not changed here.",
                    "Operational periods may be changed inside their bounds; a change applies from the next run of "
                    "the command that enforces it (a file already made keeps its expiry).",
                ],
            }
        )


class RetentionDetailView(PlatformConsoleView):
    def put(self, request, key):
        if key not in retention.BY_KEY:
            return Response({"detail": "No such data class."}, status=status.HTTP_404_NOT_FOUND)
        body = RetentionInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            services.set_retention(
                key,
                value=body.validated_data["value"],
                reason=body.validated_data["reason"],
                by=request.user,
                request=request,
            )
        except services.RetentionRefused as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=status.HTTP_400_BAD_REQUEST)
        return Response(next(row for row in retention.rows() if row["key"] == key))
