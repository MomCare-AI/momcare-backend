from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from momcare_platform.modules.pregnancy.nutrition.models import (
    MEAL_SLOT_CHOICES,
    NUTRIENT_FIELDS,
    MealEntry,
    MealPhoto,
)

PROVIDERS = [MealEntry.PROVIDER_LOCAL, MealEntry.PROVIDER_FATSECRET, MealEntry.PROVIDER_USDA_FDC]
MAX_ITEMS = 20


class ItemSerializer(serializers.Serializer):
    """One food: from a provider (``provider`` + ``food_id`` [+ ``serving_id``])
    or in her own words (``typed_name``). Never nutrient numbers."""

    provider = serializers.ChoiceField(choices=PROVIDERS, required=False)
    food_id = serializers.CharField(required=False, max_length=64)
    serving_id = serializers.CharField(required=False, max_length=64)
    servings = serializers.DecimalField(
        required=False, max_digits=5, decimal_places=2, min_value=Decimal("0.25"), max_value=Decimal("20")
    )
    typed_name = serializers.CharField(required=False, max_length=200, trim_whitespace=True)
    note = serializers.CharField(required=False, allow_blank=True, max_length=300, trim_whitespace=True)

    def validate(self, attrs):
        typed = (attrs.get("typed_name") or "").strip()
        picked = attrs.get("provider") or attrs.get("food_id")
        if typed and picked:
            raise serializers.ValidationError({"typed_name": ["Send either a food from search or a typed name."]})
        if not typed and not picked:
            raise serializers.ValidationError({"food_id": ["Choose a food from search or type what you ate."]})
        if picked and not (attrs.get("provider") and attrs.get("food_id")):
            raise serializers.ValidationError({"food_id": ["A searched food needs both provider and food_id."]})
        return attrs


class EntryCreateSerializer(ItemSerializer):
    meal_slot = serializers.ChoiceField(choices=MEAL_SLOT_CHOICES)
    date = serializers.DateField(required=False)


class EntryUpdateSerializer(serializers.Serializer):
    meal_slot = serializers.ChoiceField(choices=MEAL_SLOT_CHOICES, required=False)
    serving_id = serializers.CharField(required=False, max_length=64)
    servings = serializers.DecimalField(
        required=False, max_digits=5, decimal_places=2, min_value=Decimal("0.25"), max_value=Decimal("20")
    )
    note = serializers.CharField(required=False, allow_blank=True, max_length=300, trim_whitespace=True)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError({"detail": ["Nothing to change."]})
        return attrs


class PhotoUploadSerializer(serializers.Serializer):
    file = serializers.FileField()
    meal_slot = serializers.ChoiceField(choices=MEAL_SLOT_CHOICES, required=False, allow_blank=True)
    date = serializers.DateField(required=False)


class PhotoConfirmSerializer(serializers.Serializer):
    meal_slot = serializers.ChoiceField(choices=MEAL_SLOT_CHOICES)
    date = serializers.DateField(required=False)
    items = ItemSerializer(many=True)

    def validate_items(self, value):
        if not value:
            raise serializers.ValidationError("Say at least one food you ate (or discard the photo).")
        if len(value) > MAX_ITEMS:
            raise serializers.ValidationError(f"At most {MAX_ITEMS} foods per meal.")
        return value


def _num(value):
    return float(value) if value is not None else None


def entry_body(entry: MealEntry, *, editable: bool | None = None) -> dict:
    body = {
        "id": str(entry.pk),
        "date": entry.log_date,
        "meal_slot": entry.meal_slot,
        "source": entry.source,
        "provider": entry.provider,
        "food_id": entry.food_ref or None,
        "serving_id": entry.serving_ref or None,
        "food_name": entry.food_name,
        "serving_description": entry.serving_description,
        "serving_grams": _num(entry.serving_grams),
        "servings": _num(entry.servings),
        "note": entry.note,
        "nutrients": {field: _num(getattr(entry, field)) for field in NUTRIENT_FIELDS},
        "has_nutrients": entry.has_nutrients,
        "photo_id": str(entry.photo_id) if entry.photo_id else None,
        "created_at": entry.created_at,
        "updated_at": entry.updated_at,
    }
    if editable is not None:
        body["editable"] = editable
    return body


def photo_body(photo: MealPhoto) -> dict:
    guess = bool(photo.suggestions)
    return {
        "id": str(photo.pk),
        "status": photo.status,
        "date": photo.log_date,
        "meal_slot": photo.meal_slot or None,
        "engine": photo.engine,
        "suggestions": photo.suggestions,
        "message": (
            "We think this is the food below. Is this correct? Change anything that is wrong before you save."
            if guess
            else "We could not recognise this meal. Tell us what you ate."
        ),
        "photo_kept": photo.photo_kept,
        "expires_at": photo.asset.expires_at if photo.status == MealPhoto.STATUS_AWAITING else None,
        "decided_at": photo.decided_at,
        "created_at": photo.created_at,
    }
