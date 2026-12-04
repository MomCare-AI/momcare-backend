"""Inputs for supplies (Phase 22). Payloads are built field by field in
``supplies/services.py`` (``item_payload``, ``movement_payload``)."""

from __future__ import annotations

from rest_framework import serializers

from momcare_platform.core.common import sync
from momcare_platform.modules.pregnancy.supplies.models import CATEGORY_CHOICES, StockMovement
from momcare_platform.modules.pregnancy.supplies.services import MAX_QUANTITY


def client_time(value):
    problem = sync.check_client_time(value)
    if problem:
        raise serializers.ValidationError(problem)
    return value


class SupplyItemSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    category = serializers.ChoiceField(choices=CATEGORY_CHOICES)
    unit = serializers.CharField(max_length=20, required=False, default="unit")
    reorder_level = serializers.IntegerField(min_value=0, max_value=MAX_QUANTITY, required=False, default=0)
    description = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")

    def validate_name(self, value):
        if not value.strip():
            raise serializers.ValidationError("Give the item a name.")
        return value

    def validate_unit(self, value):
        if not value.strip():
            raise serializers.ValidationError("Say what it is counted in (tablet, strip, kit...).")
        return value


class MovementSerializer(serializers.Serializer):
    """``quantity`` is how many moved, always positive -- except an
    ``adjust``, which is signed (``-3`` = three fewer than recorded)."""

    kind = serializers.ChoiceField(choices=StockMovement.KIND_CHOICES)
    quantity = serializers.IntegerField(min_value=-MAX_QUANTITY, max_value=MAX_QUANTITY)
    occurred_at = serializers.DateTimeField(required=False, validators=[client_time])
    batch_number = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    expiry_date = serializers.DateField(required=False, allow_null=True)
    camp = serializers.UUIDField(required=False, allow_null=True)
    member = serializers.UUIDField(required=False, allow_null=True)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if attrs["kind"] == StockMovement.KIND_ADJUST and not attrs.get("note", "").strip():
            raise serializers.ValidationError({"note": "Say why the stock is adjusted."})
        return attrs


class DistributionItemSerializer(serializers.Serializer):
    """The field app's ``distribution`` sync item (handed to a woman, at a
    home visit or at a camp)."""

    supply_item = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1, max_value=MAX_QUANTITY)
    occurred_at = serializers.DateTimeField(validators=[client_time])
    batch_number = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
