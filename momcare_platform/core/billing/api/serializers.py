"""Billing payloads (Phase 23). Organisation and money only -- never a patient,
a reading or anything clinical (the usage counters are bare counts)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.utils import timezone
from rest_framework import serializers

from momcare_platform.core.billing import usage as usage_module
from momcare_platform.core.billing.models import Invoice, Plan, PlusGrant, Subscription
from momcare_platform.core.common.parsers import SafeJSONField
from momcare_platform.core.organization import features

CURRENCIES = ("PKR", "USD")


class StrictSerializer(serializers.Serializer):
    """Unknown keys are refused: a misspelt field must not vanish silently."""

    def to_internal_value(self, data):
        if hasattr(data, "keys"):
            unknown = sorted(set(data) - set(self.fields))
            if unknown:
                raise serializers.ValidationError({key: ["Unknown field."] for key in unknown})
        return super().to_internal_value(data)


def _counter_map(value, *, label: str, decimals: bool) -> dict:
    if not isinstance(value, dict):
        raise serializers.ValidationError(f"{label} must be an object of usage counters.")
    unknown = sorted(set(value) - set(usage_module.METRICS))
    if unknown:
        raise serializers.ValidationError(
            f"Unknown usage counter(s): {', '.join(unknown)}. Known: {', '.join(usage_module.METRICS)}."
        )
    clean: dict[str, int | str] = {}
    for key, raw in value.items():
        try:
            number = Decimal(str(raw))
        except InvalidOperation, ValueError:
            raise serializers.ValidationError(f"{key}: a number is required.") from None
        if not number.is_finite() or number < 0 or number > Decimal("1000000000"):
            raise serializers.ValidationError(f"{key}: between 0 and 1,000,000,000.")
        if decimals:
            exponent = number.as_tuple().exponent
            if isinstance(exponent, int) and exponent < -4:
                raise serializers.ValidationError(f"{key}: at most 4 decimal places.")
            clean[key] = str(number)
        else:
            if number != number.to_integral_value():
                raise serializers.ValidationError(f"{key}: a whole number is required.")
            clean[key] = int(number)
    return clean


class PlanInputSerializer(StrictSerializer):
    code = serializers.SlugField(max_length=40)
    name = serializers.CharField(max_length=100)
    description = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    monthly_price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal(0))
    currency = serializers.ChoiceField(choices=CURRENCIES, default="PKR")
    included = SafeJSONField(required=False, default=dict)
    unit_prices = SafeJSONField(required=False, default=dict)
    feature_keys = serializers.ListField(child=serializers.CharField(max_length=60), required=False, default=list)
    trial_days = serializers.IntegerField(min_value=0, max_value=365, default=30)
    is_active = serializers.BooleanField(default=True)

    def validate_code(self, value):
        queryset = Plan.objects.filter(code=value)
        if self.instance is not None:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise serializers.ValidationError("A plan with this code already exists.")
        return value

    def validate_included(self, value):
        return _counter_map(value, label="included", decimals=False)

    def validate_unit_prices(self, value):
        return _counter_map(value, label="unit_prices", decimals=True)

    def validate_feature_keys(self, value):
        unknown = sorted({key for key in value if key not in features.SWITCHABLE_KEYS})
        if unknown:
            raise serializers.ValidationError(
                f"Not a switchable feature: {', '.join(unknown)} (locked features are in every plan)."
            )
        return sorted(set(value))


class PlusInputSerializer(StrictSerializer):
    ends_on = serializers.DateField(required=False, allow_null=True, default=None)
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")

    def validate_ends_on(self, value):
        if value is not None and value < timezone.now().date():
            raise serializers.ValidationError("The last day cannot be in the past.")
        return value


def plus_payload(grant: PlusGrant | None) -> dict:
    """The console's view of one grant. ``active`` is false once its last day
    has passed."""
    if grant is None:
        return {"active": False, "ends_on": None, "note": "", "given_at": None, "changed_at": None}
    return {
        "active": grant.ends_on is None or grant.ends_on >= timezone.now().date(),
        "ends_on": grant.ends_on,
        "note": grant.note,
        "given_at": grant.created_at,
        "changed_at": grant.updated_at,
    }


def plan_payload(plan: Plan) -> dict:
    return {
        "id": str(plan.pk),
        "code": plan.code,
        "name": plan.name,
        "description": plan.description,
        "monthly_price": str(plan.monthly_price),
        "currency": plan.currency,
        "included": plan.included,
        "unit_prices": plan.unit_prices,
        "feature_keys": plan.feature_keys,
        "trial_days": plan.trial_days,
        "is_active": plan.is_active,
        "created_at": plan.created_at,
        "updated_at": plan.updated_at,
    }


class SubscriptionInputSerializer(StrictSerializer):
    plan = serializers.SlugField(max_length=40, help_text="The plan's code.")
    status = serializers.ChoiceField(choices=Subscription.STATUS_CHOICES)
    trial_ends_on = serializers.DateField(required=False, allow_null=True)
    current_period_start = serializers.DateField(required=False, allow_null=True)
    current_period_end = serializers.DateField(required=False, allow_null=True)
    billing_email = serializers.EmailField(max_length=254, required=False, allow_blank=True)
    notes = serializers.CharField(max_length=2000, required=False, allow_blank=True)

    def validate(self, attrs):
        current = self.context.get("current")
        plan = Plan.objects.filter(code=attrs["plan"]).first()
        if plan is None:
            raise serializers.ValidationError({"plan": ["No plan with this code."]})
        if not plan.is_active and (current is None or current.plan_id != plan.pk):
            raise serializers.ValidationError({"plan": ["This plan is retired; choose an active one."]})
        attrs["plan"] = plan
        start, end = attrs.get("current_period_start"), attrs.get("current_period_end")
        if start and end and end < start:
            raise serializers.ValidationError({"current_period_end": ["The period cannot end before it starts."]})
        if "billing_email" in attrs:
            attrs["billing_email"] = attrs["billing_email"].strip().lower()
        return attrs


def subscription_payload(subscription: Subscription | None, *, console: bool, usage: dict | None = None) -> dict:
    if subscription is None:
        return {"subscription": None, **({"usage": usage} if usage is not None else {})}
    body = {
        "id": str(subscription.pk),
        "organization_id": str(subscription.organization_id),
        "plan": plan_payload(subscription.plan),
        "status": subscription.status,
        "status_label": subscription.get_status_display(),
        "trial_ends_on": subscription.trial_ends_on,
        "current_period_start": subscription.current_period_start,
        "current_period_end": subscription.current_period_end,
        "billing_email": subscription.billing_email,
        "updated_at": subscription.updated_at,
        # Design X14, said where it is read: nothing here limits clinical care.
        "enforcement": "none: usage over the plan is shown, never blocked; billing never limits clinical care",
    }
    if console:
        body["notes"] = subscription.notes
        enabled = {key for key in features.SWITCHABLE_KEYS if features.is_enabled(key, subscription.organization_id)}
        in_plan = set(subscription.plan.feature_keys or [])
        body["features"] = {
            "in_plan": sorted(in_plan),
            "switched_on_outside_plan": sorted(enabled - in_plan),
            "in_plan_but_switched_off": sorted(in_plan - enabled),
            "note": "The plan's features are a record; the switches are changed one by one (Feature Switches).",
        }
    if usage is not None:
        body["usage"] = usage
    return body


def invoice_payload(invoice: Invoice, *, console: bool, preview: dict | None = None) -> dict:
    frozen = invoice.is_frozen
    source = (
        {
            "usage": invoice.usage,
            "lines": invoice.lines,
            "subtotal": str(invoice.subtotal) if invoice.subtotal is not None else None,
            "plan_code": invoice.plan_code,
            "plan_name": invoice.plan_name,
            "currency": invoice.currency,
        }
        if frozen or preview is None
        else preview
    )
    body = {
        "id": str(invoice.pk),
        "organization_id": str(invoice.organization_id),
        # Issued: the name it was issued to (review batch 39); a draft: today's.
        "organization_name": (invoice.billed_to_name if frozen else "") or invoice.organization.name,
        "number": invoice.number,
        "period": invoice.period_start.strftime("%Y-%m"),
        "period_start": invoice.period_start,
        "period_end": invoice.period_end,
        "status": invoice.status,
        "status_label": invoice.get_status_display(),
        # A draft's figures are a live preview; an issued invoice's are frozen.
        "frozen": frozen,
        **source,
        "due_on": invoice.due_on,
        "issued_at": invoice.issued_at,
        "paid_at": invoice.paid_at,
        "paid_reference": invoice.paid_reference,
        "voided_at": invoice.voided_at,
        "void_reason": invoice.void_reason,
        "created_at": invoice.created_at,
        "has_file": frozen,
    }
    if console:
        body["issued_by"] = _who(invoice.issued_by)
        body["marked_paid_by"] = _who(invoice.marked_paid_by)
        body["voided_by"] = _who(invoice.voided_by)
    return body


def _who(user) -> dict | None:
    if user is None:
        return None
    return {"id": str(user.pk), "email": user.email}


class InvoiceCreateSerializer(StrictSerializer):
    organization = serializers.UUIDField()
    month = serializers.CharField(max_length=7, help_text="YYYY-MM")


class InvoiceIssueSerializer(StrictSerializer):
    due_on = serializers.DateField(required=False, allow_null=True)


class InvoicePaidSerializer(StrictSerializer):
    paid_reference = serializers.CharField(max_length=100)
    paid_at = serializers.DateTimeField(required=False, allow_null=True)


class InvoiceVoidSerializer(StrictSerializer):
    reason = serializers.CharField(max_length=500)
