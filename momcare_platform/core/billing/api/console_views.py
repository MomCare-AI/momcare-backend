"""Plans and billing in the console (Phase 23, design A1). Platform admin only,
cross-tenant through ``PlatformConsoleView`` (the bypass, ``IsPlatformAdmin``).

- ``GET|POST /api/platform-admin/plans/``, ``GET|PATCH .../plans/{id}/``
- ``GET|PUT  /api/platform-admin/hospitals/{id}/subscription/``
- ``GET|PUT|DELETE /api/platform-admin/hospitals|users/{id}/plus/`` (MomCare Plus)
- ``GET      /api/platform-admin/usage/?organization=&month=``
- ``GET|POST /api/platform-admin/invoices/`` (``?organization=&status=&month=``)
- ``GET      /api/platform-admin/invoices/{id}/``
- ``POST     .../invoices/{id}/issue|mark-paid|void/``
- ``GET      .../invoices/{id}/file-link/``

Every write is audited (``PlatformAuditLog``). Money and counts only; nothing
clinical. **No action here changes what a hospital can do** (design X14).
"""

from __future__ import annotations

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from momcare_platform.core.billing import plus, services
from momcare_platform.core.billing import usage as usage_module
from momcare_platform.core.billing.api.serializers import (
    InvoiceCreateSerializer,
    InvoiceIssueSerializer,
    InvoicePaidSerializer,
    InvoiceVoidSerializer,
    PlanInputSerializer,
    PlusInputSerializer,
    SubscriptionInputSerializer,
    invoice_payload,
    plan_payload,
    plus_payload,
    subscription_payload,
)
from momcare_platform.core.billing.models import Invoice, Plan, Subscription
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.media import links
from momcare_platform.core.organization.models import Organization
from momcare_platform.core.platform_admin.api.console_views import (
    HOSPITAL_NOT_FOUND,
    USER_NOT_FOUND,
    PlatformConsoleView,
    as_uuid,
    get_account,
    get_hospital,
)

PLAN_NOT_FOUND = {"detail": "Plan not found."}
INVOICE_NOT_FOUND = {"detail": "Invoice not found."}


def refused(exc: services.BillingRefused) -> Response:
    return Response({"detail": str(exc), "code": exc.code}, status=exc.status)


def month_or_error(value):
    try:
        return usage_module.Month.parse(value, today=timezone.now().date()), None
    except usage_module.MonthError as exc:
        return None, Response({"month": [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)


# ── Plans ────────────────────────────────────────────────────────────────────


class PlanListView(PlatformConsoleView):
    def get(self, request):
        queryset = Plan.objects.all().order_by("monthly_price", "name", "pk")
        active = request.query_params.get("is_active")
        if active in ("true", "false"):
            queryset = queryset.filter(is_active=active == "true")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([plan_payload(plan) for plan in page])

    def post(self, request):
        body = PlanInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        plan = Plan(**body.validated_data)
        services.save_plan(plan, by=request.user, request=request, created=True, changes=body.validated_data)
        return Response(plan_payload(plan), status=status.HTTP_201_CREATED)


def get_plan(plan_id) -> Plan | None:
    pk = as_uuid(plan_id)
    return Plan.objects.filter(pk=pk).first() if pk else None


class PlanDetailView(PlatformConsoleView):
    def get(self, request, plan_id):
        plan = get_plan(plan_id)
        if plan is None:
            return Response(PLAN_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response({**plan_payload(plan), "subscriptions": plan.subscriptions.count()})

    def patch(self, request, plan_id):
        plan = get_plan(plan_id)
        if plan is None:
            return Response(PLAN_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = PlanInputSerializer(plan, data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        for field, value in body.validated_data.items():
            setattr(plan, field, value)
        services.save_plan(plan, by=request.user, request=request, created=False, changes=body.validated_data)
        return Response(plan_payload(plan))


# ── A hospital's subscription ────────────────────────────────────────────────


def _this_month_usage(organization_id, plan) -> dict:
    month = usage_module.Month.of(timezone.now().date())
    usage = usage_module.usage_for([organization_id], month)[organization_id]
    return {
        "month": month.label,
        "counters": usage,
        "against_plan": usage_module.against_plan(usage, plan),
    }


class HospitalSubscriptionView(PlatformConsoleView):
    def get(self, request, organization_id):
        org = get_hospital(organization_id)
        if org is None:
            return Response(HOSPITAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        subscription = Subscription.objects.select_related("plan").filter(organization=org).first()
        usage = _this_month_usage(org.pk, subscription.plan if subscription else None)
        return Response(
            {
                "organization_id": str(org.pk),
                "organization_name": org.name,
                **subscription_payload(subscription, console=True, usage=usage),
            }
        )

    def put(self, request, organization_id):
        org = get_hospital(organization_id)
        if org is None:
            return Response(HOSPITAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        current = Subscription.objects.filter(organization=org).first()
        body = SubscriptionInputSerializer(data=request.data, context={"current": current})
        body.is_valid(raise_exception=True)
        try:
            subscription = services.set_subscription(org, data=body.validated_data, by=request.user, request=request)
        except services.BillingRefused as exc:
            return refused(exc)
        subscription = Subscription.objects.select_related("plan").get(pk=subscription.pk)
        return Response(
            {
                "organization_id": str(org.pk),
                "organization_name": org.name,
                **subscription_payload(subscription, console=True),
            }
        )


# ── MomCare Plus ─────────────────────────────────────────────────────────────


class _PlusView(PlatformConsoleView):
    """``GET`` the Plus given (``{active, ends_on, note, ...}``), ``PUT``
    ``{ends_on?, note?}`` to give it or change it (no ``ends_on`` = until
    ended), ``DELETE`` to end it now. Takes no payment."""

    def target(self, pk) -> tuple[dict | None, Response | None]:
        raise NotImplementedError

    def get(self, request, target_id):
        target, error = self.target(target_id)
        return error or Response(plus_payload(plus.current_grant(**(target or {}))))

    def put(self, request, target_id):
        target, error = self.target(target_id)
        if error:
            return error
        body = PlusInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        grant = plus.give(**(target or {}), **body.validated_data, by=request.user, request=request)
        return Response(plus_payload(grant))

    def delete(self, request, target_id):
        target, error = self.target(target_id)
        if error:
            return error
        plus.end(**(target or {}), by=request.user, request=request)
        return Response(plus_payload(None))


class HospitalPlusView(_PlusView):
    """Plus for every patient of one hospital."""

    def target(self, pk):
        org = get_hospital(pk)
        if org is None:
            return None, Response(HOSPITAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return {"organization": org}, None


class AccountPlusView(_PlusView):
    """Plus for one mother's account (400 ``not_a_patient`` for any other)."""

    def target(self, pk):
        user = get_account(pk)
        if user is None:
            return None, Response(USER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if user.role is None or user.role.code != settings.ROLE_PATIENT:
            return None, Response(
                {"detail": "Only a patient's account can have Plus.", "code": "not_a_patient"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return {"user": user}, None


# ── Usage ────────────────────────────────────────────────────────────────────


class UsageView(PlatformConsoleView):
    """One month's usage per hospital (approved and suspended ones), paged;
    ``?organization=`` for one. A fixed number of aggregate queries per page."""

    def get(self, request):
        month, error = month_or_error(request.query_params.get("month"))
        if error:
            return error
        hospitals = Organization.objects.filter(
            status__in=[Organization.STATUS_APPROVED, Organization.STATUS_SUSPENDED]
        ).order_by("name", "pk")
        organization = request.query_params.get("organization")
        if organization:
            pk = as_uuid(organization)
            hospitals = hospitals.filter(pk=pk) if pk else hospitals.none()
        paginator = DefaultPagination()
        page = list(paginator.paginate_queryset(hospitals, request, view=self))
        ids = [org.pk for org in page]
        usage = usage_module.usage_for(ids, month)
        plans = {
            sub.organization_id: sub
            for sub in Subscription.objects.select_related("plan").filter(organization_id__in=ids)
        }
        rows = []
        for org in page:
            subscription = plans.get(org.pk)
            plan = subscription.plan if subscription else None
            rows.append(
                {
                    "organization_id": str(org.pk),
                    "organization_name": org.name,
                    "status": org.status,
                    "plan": plan.code if plan else None,
                    "subscription_status": subscription.status if subscription else None,
                    "counters": usage[org.pk],
                    "against_plan": usage_module.against_plan(usage[org.pk], plan),
                }
            )
        response = paginator.get_paginated_response(rows)
        response.data["month"] = month.label
        response.data["snapshot_metrics"] = list(usage_module.SNAPSHOT_METRICS)
        return response


# ── Invoices ─────────────────────────────────────────────────────────────────


def _invoices():
    return Invoice.objects.select_related("organization", "issued_by", "marked_paid_by", "voided_by")


def get_invoice(invoice_id) -> Invoice | None:
    pk = as_uuid(invoice_id)
    return _invoices().filter(pk=pk).first() if pk else None


class InvoiceListView(PlatformConsoleView):
    def get(self, request):
        params = request.query_params
        queryset = _invoices()
        organization = as_uuid(params.get("organization"))
        if organization:
            queryset = queryset.filter(organization_id=organization)
        if params.get("status") in dict(Invoice.STATUS_CHOICES):
            queryset = queryset.filter(status=params["status"])
        if params.get("month"):
            month, error = month_or_error(params["month"])
            if error:
                return error
            queryset = queryset.filter(period_start=month.first_day)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-period_start", "-created_at", "pk"), request, view=self)
        # Drafts in a list show their stored (empty) figures; open one for the preview.
        return paginator.get_paginated_response([invoice_payload(invoice, console=True) for invoice in page])

    def post(self, request):
        body = InvoiceCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        org = get_hospital(body.validated_data["organization"])
        if org is None:
            return Response(HOSPITAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        month, error = month_or_error(body.validated_data["month"])
        if error:
            return error
        try:
            with transaction.atomic():
                invoice = services.create_draft(org, month, by=request.user, request=request)
        except services.BillingRefused as exc:
            return refused(exc)
        except IntegrityError:
            return Response(
                {"detail": "This hospital already has an invoice for that month.", "code": "invoice_exists"},
                status=status.HTTP_409_CONFLICT,
            )
        fresh = _invoices().get(pk=invoice.pk)
        return Response(
            invoice_payload(fresh, console=True, preview=services.preview(fresh)), status=status.HTTP_201_CREATED
        )


class InvoiceDetailView(PlatformConsoleView):
    def get(self, request, invoice_id):
        invoice = get_invoice(invoice_id)
        if invoice is None:
            return Response(INVOICE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        preview = services.preview(invoice) if not invoice.is_frozen else None
        return Response(invoice_payload(invoice, console=True, preview=preview))


class InvoiceActionView(PlatformConsoleView):
    invoice_action: str = ""

    def post(self, request, invoice_id):
        invoice = get_invoice(invoice_id)
        if invoice is None:
            return Response(INVOICE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            if self.invoice_action == "issue":
                body = InvoiceIssueSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.issue(invoice, by=request.user, due_on=body.validated_data.get("due_on"), request=request)
            elif self.invoice_action == "mark-paid":
                body = InvoicePaidSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.mark_paid(
                    invoice,
                    by=request.user,
                    reference=body.validated_data["paid_reference"].strip(),
                    paid_at=body.validated_data.get("paid_at"),
                    request=request,
                )
            elif self.invoice_action == "void":
                body = InvoiceVoidSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.void(invoice, by=request.user, reason=body.validated_data["reason"].strip(), request=request)
        except services.BillingRefused as exc:
            return refused(exc)
        fresh = _invoices().get(pk=invoice.pk)
        preview = services.preview(fresh) if not fresh.is_frozen else None
        return Response(invoice_payload(fresh, console=True, preview=preview))


class InvoiceFileLinkView(PlatformConsoleView):
    def get(self, request, invoice_id):
        invoice = get_invoice(invoice_id)
        if invoice is None:
            return Response(INVOICE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            asset = services.invoice_file(invoice, by=request.user)
        except services.BillingRefused as exc:
            return refused(exc)
        return Response({**links.mint_link(asset, request=request), "file_expires_at": asset.expires_at})
