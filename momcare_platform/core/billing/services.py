"""Billing actions (Phase 23, design A1), one function per action. Each makes
the change and writes its ``PlatformAuditLog`` row, so the console and any
later caller leave the same trail.

**Never a gate (design X14).** Nothing here changes what a hospital can do:
no status, limit or unpaid invoice suspends a hospital, refuses a reading, an
alert, an SOS or the escalation ladder. ``past_due`` is a label a person sets
and reads; suspending a hospital stays ``organization/review.py``'s human
decision.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import connection, transaction
from django.db.models import BigIntegerField
from django.db.models.functions import Cast, Substr
from django.utils import timezone

from momcare_platform.core.billing import usage as usage_module
from momcare_platform.core.billing.models import Invoice, Plan, Subscription
from momcare_platform.core.common.pdf import render_pdf
from momcare_platform.core.platform_admin import audit
from momcare_platform.core.platform_admin.models import PlatformAuditLog

logger = logging.getLogger(__name__)

CENT = Decimal("0.01")
DEFAULT_DUE_DAYS = 14
# Invoice.subtotal is numeric(14, 2).
SUBTOTAL_LIMIT = Decimal(10) ** 12


class BillingRefused(Exception):
    """A billing action that does not fit the record's state; safe to show."""

    def __init__(self, message: str, code: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


# ── Plans ────────────────────────────────────────────────────────────────────


def save_plan(plan: Plan, *, by, request=None, created: bool, changes: dict) -> Plan:
    plan.save()
    audit.record(
        actor=by,
        action="plan.created" if created else "plan.updated",
        target_type=PlatformAuditLog.TARGET_PLAN,
        target_id=plan.pk,
        target_label=f"{plan.name} ({plan.code})",
        metadata={"fields": sorted(changes)},
        request=request,
    )
    return plan


# ── Subscriptions ────────────────────────────────────────────────────────────


@transaction.atomic
def set_subscription(organization, *, data: dict, by, request=None) -> Subscription:
    """Create or change a hospital's subscription. A new trial with no end date
    gets the plan's ``trial_days`` from today."""
    existing = Subscription.objects.select_for_update().filter(organization=organization).first()
    created = existing is None
    if existing is not None and existing.trial_ends_on is not None and "trial_ends_on" in data:
        if data["trial_ends_on"] is None:
            # Review batch 63: clearing it made the trial months invoiceable
            # (a month is a trial month by this date, whatever the status).
            raise BillingRefused(
                "A trial's end date cannot be removed; set another date instead.", "trial_end_required", status=400
            )
    before = {} if existing is None else {"plan": existing.plan.code, "status": existing.status}
    subscription = existing if existing is not None else Subscription(organization=organization)
    for field, value in data.items():
        setattr(subscription, field, value)
    if subscription.status == Subscription.STATUS_TRIALING and subscription.trial_ends_on is None:
        subscription.trial_ends_on = timezone.now().date() + timedelta(days=subscription.plan.trial_days)
    subscription.changed_by = by
    subscription.save()
    audit.record(
        actor=by,
        action="subscription.created" if created else "subscription.updated",
        target_type=PlatformAuditLog.TARGET_ORGANIZATION,
        target_id=organization.pk,
        target_label=organization.name,
        organization=organization,
        metadata={
            "from": before,
            "to": {"plan": subscription.plan.code, "status": subscription.status},
            "fields": sorted(data),
        },
        request=request,
    )
    return subscription


# ── Invoices ─────────────────────────────────────────────────────────────────


def price_lines(plan: Plan, usage: dict) -> tuple[list[dict], Decimal]:
    """The plan line plus one line per priced counter above its included
    amount. A counter the plan does not price adds nothing (it stays visible
    in the invoice's frozen ``usage``)."""
    lines = [
        {
            "code": "plan",
            "label": f"{plan.name} plan (monthly)",
            "quantity": 1,
            "unit_price": str(money(plan.monthly_price)),
            "amount": str(money(plan.monthly_price)),
        }
    ]
    total = money(plan.monthly_price)
    for key, (label, unit) in usage_module.METRICS.items():
        price = (plan.unit_prices or {}).get(key)
        if price in (None, ""):
            continue
        used = Decimal(str(usage.get(key) or 0))
        included = Decimal(str((plan.included or {}).get(key) or 0))
        billable = max(Decimal(0), used - included)
        amount = money(billable * Decimal(str(price)))
        lines.append(
            {
                "code": key,
                "label": f"{label} above the included {included.normalize():f} {unit}",
                # ":f": a bare normalize() printed 100 as "1E+2" on the frozen invoice.
                "used": f"{used.normalize():f}",
                "included": f"{included.normalize():f}",
                "quantity": f"{billable.normalize():f}",
                "unit_price": str(Decimal(str(price))),
                "amount": str(amount),
            }
        )
        total += amount
    return lines, money(total)


def preview(invoice: Invoice) -> dict:
    """What a draft would say if it were issued now (live, not stored)."""
    subscription = Subscription.objects.select_related("plan").filter(organization_id=invoice.organization_id).first()
    month = usage_module.Month(invoice.period_start, invoice.period_end)
    usage = usage_module.usage_for([invoice.organization_id], month)[invoice.organization_id]
    if subscription is None:
        return {"usage": usage, "lines": [], "subtotal": None, "plan_code": "", "plan_name": "", "currency": ""}
    lines, subtotal = price_lines(subscription.plan, usage)
    return {
        "usage": usage,
        "lines": lines,
        "subtotal": str(subtotal),
        "plan_code": subscription.plan.code,
        "plan_name": subscription.plan.name,
        "currency": subscription.plan.currency,
    }


def _refuse_before_subscription(organization, subscription, month: usage_module.Month) -> None:
    """Review batch 63: a month that ended before the hospital existed or its
    subscription began could be drafted and issued (a whole plan price for a
    month nobody used). The subscription's own row date is not used: a console
    may record a hospital's subscription after it began."""
    started = timezone.localdate(organization.created_at)
    if subscription.current_period_start is not None:
        started = max(started, subscription.current_period_start)
    if month.last_day < started:
        raise BillingRefused("That month ended before this hospital's subscription began.", "before_subscription")


def _refuse_changed_plan(invoice: Invoice, subscription) -> None:
    """Review batch 63: issue priced with the plan current at issue time, so a
    plan changed after the draft billed the month at prices it never had."""
    if invoice.plan_code and invoice.plan_code != subscription.plan.code:
        raise BillingRefused(
            "The hospital's plan changed after this draft was made; void it and draft the month again.",
            "plan_changed",
        )


@transaction.atomic
def create_draft(organization, month: usage_module.Month, *, by, request=None) -> Invoice:
    subscription = Subscription.objects.select_related("plan").filter(organization=organization).first()
    if subscription is None:
        raise BillingRefused("This hospital has no subscription to invoice.", "no_subscription")
    _refuse_before_subscription(organization, subscription, month)
    if (
        Invoice.objects.filter(organization=organization, period_start=month.first_day)
        .exclude(status=Invoice.STATUS_VOID)
        .exists()
    ):
        raise BillingRefused("This hospital already has an invoice for that month.", "invoice_exists")
    invoice = Invoice.objects.create(
        organization=organization,
        period_start=month.first_day,
        period_end=month.last_day,
        currency=subscription.plan.currency,
        plan_code=subscription.plan.code,
        plan_name=subscription.plan.name,
        created_by=by,
    )
    _audit(invoice, "invoice.drafted", by=by, request=request, metadata={"month": month.label})
    return invoice


def _next_number(year: int) -> str:
    # One issuer at a time per year (a transaction-scoped advisory lock), so two
    # admins issuing at once cannot take the same number; the unique constraint
    # is the backstop.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [230_000 + year])
    prefix = f"MC-{year}-"
    # Ordered by the number after the prefix, not as text: "MC-2027-100000"
    # sorts before "MC-2027-99999" as a string (review batch 63).
    last = (
        Invoice.objects.filter(number__startswith=prefix)
        .annotate(_sequence=Cast(Substr("number", len(prefix) + 1), BigIntegerField()))
        .order_by("-_sequence")
        .values_list("number", flat=True)
        .first()
    )
    sequence = int(last.rsplit("-", 1)[1]) + 1 if last else 1
    return f"{prefix}{sequence:05d}"


@transaction.atomic
def issue(invoice: Invoice, *, by, due_on=None, request=None) -> Invoice:
    """Freeze the month's usage and the plan's prices onto the invoice, number
    it and tell the hospital's administrators. Only a draft of a month that
    has ended, of a hospital whose subscription is not in its trial."""
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status != Invoice.STATUS_DRAFT:
        raise BillingRefused("Only a draft can be issued.", "invalid_transition")
    today = timezone.now().date()
    month = usage_module.Month(invoice.period_start, invoice.period_end)
    if not month.has_ended(today):
        raise BillingRefused("The month has not ended yet; its usage is still growing.", "period_not_ended")
    subscription = Subscription.objects.select_related("plan").filter(organization_id=invoice.organization_id).first()
    if subscription is None:
        raise BillingRefused("This hospital has no subscription to invoice.", "no_subscription")
    _refuse_before_subscription(invoice.organization, subscription, month)
    _refuse_changed_plan(invoice, subscription)
    # The trial is judged by its end date whatever the status now (review batch
    # 55: once a trialing hospital was set active, its trial months could be issued).
    in_trial = (
        subscription.trial_ends_on >= invoice.period_end
        if subscription.trial_ends_on is not None
        else subscription.status == Subscription.STATUS_TRIALING
    )
    if in_trial:
        raise BillingRefused("That month falls inside the hospital's free trial.", "in_trial")
    if due_on is not None and due_on < today:
        raise BillingRefused("The due date cannot be in the past.", "invalid_due_date", status=400)
    usage = usage_module.usage_for([invoice.organization_id], month)[invoice.organization_id]
    lines, subtotal = price_lines(subscription.plan, usage)
    if subtotal >= SUBTOTAL_LIMIT:
        # The column holds 12 digits before the point: a plan priced per unit
        # at its maximum overflowed it, a 500 after the number was taken.
        raise BillingRefused(
            "This invoice's total is too large to issue; check the plan's prices.", "too_large", status=400
        )
    now = timezone.now()
    invoice.number = _next_number(now.year)
    invoice.billed_to_name = invoice.organization.name
    invoice.plan_code = subscription.plan.code
    invoice.plan_name = subscription.plan.name
    invoice.currency = subscription.plan.currency
    invoice.usage = usage
    invoice.lines = lines
    invoice.subtotal = subtotal
    invoice.status = Invoice.STATUS_ISSUED
    invoice.issued_at = now
    invoice.issued_by = by
    invoice.due_on = due_on or (today + timedelta(days=DEFAULT_DUE_DAYS))
    invoice.save()
    _audit(
        invoice,
        "invoice.issued",
        by=by,
        request=request,
        metadata={"number": invoice.number, "subtotal": str(subtotal), "currency": invoice.currency},
    )
    _tell_hospital_admins(invoice)
    return invoice


@transaction.atomic
def mark_paid(invoice: Invoice, *, by, reference: str, paid_at=None, request=None) -> Invoice:
    """Recorded by hand: no payment gateway is connected (``payments.py``)."""
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status != Invoice.STATUS_ISSUED:
        raise BillingRefused("Only an issued invoice can be marked paid.", "invalid_transition")
    now = timezone.now()
    paid_at = paid_at or now
    if paid_at > now + timedelta(minutes=5):
        raise BillingRefused("The payment date cannot be in the future.", "invalid_paid_at", status=400)
    if invoice.issued_at is not None and paid_at < invoice.issued_at - timedelta(days=1):
        raise BillingRefused("The payment cannot predate the invoice.", "invalid_paid_at", status=400)
    invoice.status = Invoice.STATUS_PAID
    invoice.paid_at = paid_at
    invoice.paid_reference = reference
    invoice.marked_paid_by = by
    invoice.save()
    _audit(invoice, "invoice.marked_paid", by=by, request=request, note=reference)
    return invoice


@transaction.atomic
def void(invoice: Invoice, *, by, reason: str, request=None) -> Invoice:
    """A draft or an issued invoice; a paid one stays (a refund is outside the
    platform, and the record of the payment must not vanish)."""
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status not in (Invoice.STATUS_DRAFT, Invoice.STATUS_ISSUED):
        raise BillingRefused("A paid or voided invoice cannot be voided.", "invalid_transition")
    invoice.status = Invoice.STATUS_VOID
    invoice.voided_at = timezone.now()
    invoice.void_reason = reason
    invoice.voided_by = by
    invoice.save()
    _audit(invoice, "invoice.voided", by=by, request=request, note=reason)
    return invoice


def _audit(invoice: Invoice, action: str, *, by, request=None, note: str = "", metadata: dict | None = None) -> None:
    audit.record(
        actor=by,
        action=action,
        target_type=PlatformAuditLog.TARGET_INVOICE,
        target_id=invoice.pk,
        target_label=invoice.number or f"Draft {invoice.period_start:%Y-%m}",
        organization=invoice.organization,
        note=note,
        metadata={"period": invoice.period_start.strftime("%Y-%m"), **(metadata or {})},
        request=request,
    )


def _tell_hospital_admins(invoice: Invoice) -> None:
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.core.notifications.channels import notify  # noqa: PLC0415
    from momcare_platform.core.notifications.models import Notification  # noqa: PLC0415
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    with bypass_rls():
        admins = list(
            User.objects.filter(
                organization_id=invoice.organization_id, role__code=settings.ROLE_HOSPITAL_ADMIN, is_active=True
            )
        )
    notify(
        admins,
        notification_type=Notification.TYPE_INVOICE_ISSUED,
        text=f"Invoice {invoice.number} for {invoice.period_start:%B %Y} was issued "
        f"({invoice.currency} {invoice.subtotal}, due {invoice.due_on:%d %b %Y}).",
        target_kind=Notification.TARGET_INVOICE,
        target_id=invoice.pk,
    )


# ── The PDF ──────────────────────────────────────────────────────────────────


def invoice_file(invoice: Invoice, *, by):
    """The invoice as a PDF (an issued, paid or voided one), built from the
    frozen lines -- one source of truth -- and kept while it has not expired and
    the status it shows is still the invoice's. Returns the ``MediaAsset``."""
    from momcare_platform.core.common import retention  # noqa: PLC0415
    from momcare_platform.core.media.models import MediaAsset  # noqa: PLC0415
    from momcare_platform.core.media.services import store_generated  # noqa: PLC0415

    if invoice.status == Invoice.STATUS_DRAFT or not invoice.number:
        raise BillingRefused("A draft has no file; issue it first.", "draft_has_no_file")
    asset = invoice.file
    if (
        asset is not None
        and asset.has_file
        and invoice.file_status == invoice.status
        and (asset.expires_at is None or asset.expires_at > timezone.now())
    ):
        return asset
    data = render_invoice_pdf(invoice)
    asset = store_generated(
        data,
        filename=f"momcare-invoice-{invoice.number}.pdf",
        mime_type="application/pdf",
        extension="pdf",
        organization=invoice.organization,
        created_by=by,
        category=MediaAsset.CATEGORY_INVOICE,
        purpose=MediaAsset.PURPOSE_REPORT_EXPORT,
        expires_at=timezone.now() + timedelta(hours=retention.effective("report_exports")),
    )
    Invoice.objects.filter(pk=invoice.pk).update(file=asset, file_status=invoice.status)
    invoice.file, invoice.file_status = asset, invoice.status
    return asset


def render_invoice_pdf(invoice: Invoice) -> bytes:
    org = invoice.organization
    status_line = {
        Invoice.STATUS_ISSUED: f"Status: issued {invoice.issued_at:%d %b %Y}, due {invoice.due_on:%d %b %Y}",
        Invoice.STATUS_PAID: f"Status: paid {invoice.paid_at:%d %b %Y} (reference {invoice.paid_reference})"
        if invoice.paid_at
        else "Status: paid",
        Invoice.STATUS_VOID: f"Status: VOID ({invoice.void_reason})",
    }.get(invoice.status, "")
    lines = [
        f"Invoice {invoice.number}",
        f"Billed to: {invoice.billed_to_name or org.name}",
        f"Period: {invoice.period_start:%d %b %Y} to {invoice.period_end:%d %b %Y} (UTC calendar month)",
        f"Plan: {invoice.plan_name} ({invoice.plan_code})",
        status_line,
        "Amounts in "
        + invoice.currency
        + ". No tax is calculated by MomCare; this is a record of the service, not a tax invoice.",
    ]
    priced = [
        [line["label"], str(line.get("quantity", "")), line["unit_price"], line["amount"]] for line in invoice.lines
    ]
    priced.append(["Subtotal", "", "", str(invoice.subtotal)])
    usage = invoice.usage or {}
    usage_rows = [[label, str(usage.get(key, "")), unit] for key, (label, unit) in usage_module.METRICS.items()]
    usage_rows.append(
        [
            "AI cost reported by the provider (USD, not billed)",
            str(usage.get("ai_cost_usd") if usage.get("ai_cost_usd") is not None else "not reported"),
            "USD",
        ]
    )
    return render_pdf(
        f"MomCare invoice {invoice.number}",
        lines,
        [(["Item", "Quantity", "Unit price", "Amount"], priced), (["Usage counted", "Value", "Unit"], usage_rows)],
    )
