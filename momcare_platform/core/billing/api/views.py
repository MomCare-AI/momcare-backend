"""A hospital's own billing (Phase 23, design A1): web ``Organization`` folder.

- ``GET /api/organization/me/subscription/`` -- its plan, status and this
  month's usage beside the plan's soft limits;
- ``GET /api/organization/me/invoices/`` (``?status=``), ``.../{id}/`` and
  ``.../{id}/file-link/`` -- issued, paid and voided invoices (never a draft).

Hospital administrators only (billing is the hospital's governance, not
clinical work). Scoped to the caller's hospital before any lookup; another
hospital's invoice is a 404. Read-only: the hospital never changes billing.
"""

from __future__ import annotations

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.billing import services
from momcare_platform.core.billing import usage as usage_module
from momcare_platform.core.billing.api.serializers import invoice_payload, subscription_payload
from momcare_platform.core.billing.models import Invoice, Subscription
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsHospitalAdmin
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin
from momcare_platform.core.media import links

NOT_FOUND = {"detail": "Invoice not found."}
NO_HOSPITAL = {"detail": "This account is not attached to a hospital."}


class HospitalBillingView(OrganizationScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsHospitalAdmin]

    def invoices(self):
        # The hospital's own: an account with no hospital (a superuser) has none
        # here -- the console is where invoices are read across hospitals.
        if self.request.user.organization_id is None:
            return Invoice.objects.none()
        # A voided draft was never issued (no number, no lines): not hers to
        # read either -- its PDF said "Invoice None".
        return (
            self.scope_to_organization(Invoice.objects.select_related("organization"))
            .exclude(status=Invoice.STATUS_DRAFT)
            .exclude(number__isnull=True)
        )


class MySubscriptionView(HospitalBillingView):
    def get(self, request):
        org_id = request.user.organization_id
        if org_id is None:
            return Response(NO_HOSPITAL, status=status.HTTP_404_NOT_FOUND)
        subscription = (
            self.scope_to_organization(Subscription.objects.select_related("plan"))
            .filter(organization_id=org_id)
            .first()
        )
        month = usage_module.Month.of(timezone.now().date())
        # Under the bypass, as the console computes it (review batch 55): her
        # readings moved to the receiver on a transfer, so this hospital's own
        # session could not credit the months it held her. Every query of
        # usage_for names the hospital ids it is given.
        with bypass_rls():
            usage = usage_module.usage_for([org_id], month)[org_id]
        return Response(
            subscription_payload(
                subscription,
                console=False,
                usage={
                    "month": month.label,
                    "counters": usage,
                    "against_plan": usage_module.against_plan(usage, subscription.plan if subscription else None),
                },
            )
        )


class MyInvoiceListView(HospitalBillingView):
    def get(self, request):
        queryset = self.invoices()
        if request.query_params.get("status") in (Invoice.STATUS_ISSUED, Invoice.STATUS_PAID, Invoice.STATUS_VOID):
            queryset = queryset.filter(status=request.query_params["status"])
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-period_start", "-created_at", "pk"), request, view=self)
        return paginator.get_paginated_response([invoice_payload(invoice, console=False) for invoice in page])


def _as_uuid(value):
    import uuid  # noqa: PLC0415

    try:
        return uuid.UUID(str(value))
    except ValueError, TypeError:
        return None


class MyInvoiceDetailView(HospitalBillingView):
    def get(self, request, invoice_id):
        pk = _as_uuid(invoice_id)
        invoice = self.invoices().filter(pk=pk).first() if pk else None
        if invoice is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(invoice_payload(invoice, console=False))


class MyInvoiceFileLinkView(HospitalBillingView):
    def get(self, request, invoice_id):
        pk = _as_uuid(invoice_id)
        invoice = self.invoices().filter(pk=pk).first() if pk else None
        if invoice is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            asset = services.invoice_file(invoice, by=request.user)
        except services.BillingRefused as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=exc.status)
        return Response({**links.mint_link(asset, request=request), "file_expires_at": asset.expires_at})
