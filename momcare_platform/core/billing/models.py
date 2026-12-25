"""Plans, subscriptions and invoices (Phase 23, design A1).

Billing is a **record**, never a gate (design X14): nothing here suspends a
hospital, limits a reading, an alert, an SOS or the escalation ladder. A plan's
included amounts are *soft* -- usage over them is shown, never enforced -- and a
``past_due`` subscription changes nothing by itself; suspending a hospital stays
the existing human decision (``organization/review.py``).

- ``Plan``: the platform catalogue (no tenant, no RLS, like ``geo`` and the band
  models). Prices in the plan's currency (PKR by default).
- ``Subscription``: one per hospital (RLS on ``organization_id``).
- ``Invoice``: a hospital's bill for one calendar month (RLS on
  ``organization_id``). A draft is a live preview; **issuing freezes** the usage
  counters and the plan's prices onto the row (``usage``, ``lines``,
  ``subtotal``), so a later price change or a late reading never rewrites a bill.
  Payment is marked by hand (``mark_paid``): no payment gateway is connected
  (``payments.py`` declares the interface only).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models import Q

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel


class Plan(UUIDPrimaryKeyModel, TimeStampedModel):
    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=500, blank=True)
    monthly_price = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="PKR")
    # Soft limits per usage counter (``usage.METRICS`` keys): shown against the
    # month's usage, never enforced.
    included = models.JSONField(default=dict, blank=True)
    # Price per unit above the included amount, per counter (decimal strings in
    # the plan's currency). A counter with no price is shown on the invoice's
    # usage and costs nothing.
    unit_prices = models.JSONField(default=dict, blank=True)
    # The switchable feature keys this plan is sold with (design §9.5): a
    # record the console compares with the hospital's switches, never applied
    # automatically -- switching stays the per-feature, audited console action.
    feature_keys = models.JSONField(default=list, blank=True)
    trial_days = models.PositiveSmallIntegerField(default=30)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["monthly_price", "name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.code})"


class Subscription(UUIDPrimaryKeyModel, TimeStampedModel):
    STATUS_TRIALING = "trialing"
    STATUS_ACTIVE = "active"
    STATUS_PAST_DUE = "past_due"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_TRIALING, "Trial"),
        (STATUS_ACTIVE, "Active"),
        (STATUS_PAST_DUE, "Past due"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    organization = models.OneToOneField(
        "organization.Organization", on_delete=models.PROTECT, related_name="subscription"
    )
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="subscriptions")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_TRIALING)
    trial_ends_on = models.DateField(null=True, blank=True)
    current_period_start = models.DateField(null=True, blank=True)
    current_period_end = models.DateField(null=True, blank=True)
    billing_email = models.EmailField(max_length=254, blank=True)
    # The platform team's own note (never shown to the hospital).
    notes = models.TextField(blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~Q(status="trialing") | Q(trial_ends_on__isnull=False),
                name="billing_trial_has_an_end",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.organization_id} on {self.plan_id} ({self.status})"


class Invoice(UUIDPrimaryKeyModel, TimeStampedModel):
    STATUS_DRAFT = "draft"
    STATUS_ISSUED = "issued"
    STATUS_PAID = "paid"
    STATUS_VOID = "void"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_ISSUED, "Issued"),
        (STATUS_PAID, "Paid"),
        (STATUS_VOID, "Void"),
    ]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="invoices")
    # Assigned when issued (``MC-YYYY-NNNNN``); a draft has none.
    number = models.CharField(max_length=20, null=True, blank=True, unique=True)
    # A calendar month: the first and last day.
    period_start = models.DateField()
    period_end = models.DateField()
    # Frozen at issue (a draft computes them on read).
    # The hospital's name as it was when the invoice was issued (review batch 39:
    # a rebuilt PDF printed a later name on an invoice issued under the old one).
    billed_to_name = models.CharField(max_length=255, blank=True)
    plan_code = models.CharField(max_length=40, blank=True)
    plan_name = models.CharField(max_length=100, blank=True)
    currency = models.CharField(max_length=3, default="PKR")
    usage = models.JSONField(default=dict, blank=True)
    lines = models.JSONField(default=list, blank=True)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    due_on = models.DateField(null=True, blank=True)
    issued_at = models.DateTimeField(null=True, blank=True)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    paid_at = models.DateTimeField(null=True, blank=True)
    paid_reference = models.CharField(max_length=100, blank=True)
    marked_paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=500, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    # The last PDF rendered (expires like every generated file) and the status
    # it was rendered for: a status change renders a new one.
    file = models.ForeignKey("media.MediaAsset", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    file_status = models.CharField(max_length=10, blank=True)

    class Meta:
        ordering = ["-period_start", "-created_at"]
        indexes = [models.Index(fields=["organization", "-period_start"])]
        constraints = [
            # One live invoice per hospital per month; a voided one can be
            # replaced by a new draft.
            models.UniqueConstraint(
                fields=["organization", "period_start"],
                condition=~Q(status="void"),
                name="billing_one_live_invoice_per_month",
            ),
            models.CheckConstraint(
                # A voided draft was never issued, so it may have no number.
                condition=Q(status__in=["draft", "void"])
                | Q(number__isnull=False, subtotal__isnull=False, issued_at__isnull=False),
                name="billing_issued_invoice_is_frozen",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.number or 'draft'} {self.organization_id} {self.period_start:%Y-%m}"

    @property
    def is_frozen(self) -> bool:
        return self.status != self.STATUS_DRAFT


class PlusGrant(UUIDPrimaryKeyModel, TimeStampedModel):
    """MomCare Plus given by the platform to a hospital (all its patients) or to
    one mother (``billing/plus.py``). Exactly one of the two. Platform-only RLS:
    no tenant session reads it; her app is told only her own plan."""

    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    # The last day it works; null = until it is ended.
    ends_on = models.DateField(null=True, blank=True)
    # The platform team's own note (a payment reference, say); never shown to her.
    note = models.CharField(max_length=300, blank=True)
    granted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(organization__isnull=False, user__isnull=True)
                | Q(organization__isnull=True, user__isnull=False),
                name="billing_plus_for_a_hospital_or_a_person",
            ),
            models.UniqueConstraint(
                fields=["organization"], condition=Q(ended_at__isnull=True), name="billing_one_open_plus_per_hospital"
            ),
            models.UniqueConstraint(
                fields=["user"], condition=Q(ended_at__isnull=True), name="billing_one_open_plus_per_person"
            ),
        ]

    def __str__(self) -> str:
        return f"Plus for {self.organization_id or self.user_id}"
