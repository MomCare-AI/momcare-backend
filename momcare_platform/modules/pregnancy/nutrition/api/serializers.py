from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from momcare_platform.modules.pregnancy.nutrition import photo_analysis
from momcare_platform.modules.pregnancy.nutrition.models import (
    DRINK_CHOICES,
    DRINK_WATER,
    MEAL_SLOT_CHOICES,
    NUTRIENT_FIELDS,
    WATER_MAX_ML,
    WATER_MIN_ML,
    HydrationEntry,
    MealEntry,
    MealPhoto,
)

PROVIDERS = [
    MealEntry.PROVIDER_PK_DISHES,
    MealEntry.PROVIDER_LOCAL,
    MealEntry.PROVIDER_FATSECRET,
    MealEntry.PROVIDER_USDA_FDC,
]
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
    # A portion by weight (the meal-photo estimate she accepted or corrected),
    # instead of ``servings``: measured against ``serving_id`` or the food's 100 g.
    # Whole grams: a portion estimate is never finer, and on the 100 g serving a
    # whole gram is exactly the entry's precision (servings to the cent).
    grams = serializers.IntegerField(required=False, min_value=1, max_value=3000)
    typed_name = serializers.CharField(required=False, max_length=200, trim_whitespace=True)
    note = serializers.CharField(required=False, allow_blank=True, max_length=300, trim_whitespace=True)

    def validate(self, attrs):
        if attrs.get("grams") is not None and attrs.get("servings") is not None:
            raise serializers.ValidationError({"grams": ["Send grams or servings, not both."]})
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
    # Optional: her app's id for this entry; a retry answers the stored one.
    client_id = serializers.UUIDField(required=False)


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


class PhotoEstimateSerializer(serializers.Serializer):
    """Her edited list for a fresh total; nothing is saved."""

    items = ItemSerializer(many=True)

    def validate_items(self, value):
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
        "client_id": str(entry.client_id) if entry.client_id else None,
        "removed": entry.is_deleted,
        "created_at": entry.created_at,
        "updated_at": entry.updated_at,
    }
    if editable is not None:
        body["editable"] = editable
    return body


# ── Her water log (11 Dec 2026) ──────────────────────────────────────────────


class WaterCreateSerializer(serializers.Serializer):
    amount_ml = serializers.IntegerField(min_value=WATER_MIN_ML, max_value=WATER_MAX_ML)
    drink = serializers.ChoiceField(choices=DRINK_CHOICES, required=False, default=DRINK_WATER)
    date = serializers.DateField(required=False)
    client_id = serializers.UUIDField(required=False, allow_null=True)


class WaterUpdateSerializer(serializers.Serializer):
    amount_ml = serializers.IntegerField(min_value=WATER_MIN_ML, max_value=WATER_MAX_ML, required=False)
    drink = serializers.ChoiceField(choices=DRINK_CHOICES, required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError({"detail": ["Nothing to change."]})
        return attrs


def water_body(entry: HydrationEntry, *, editable: bool | None = None) -> dict:
    body = {
        "id": str(entry.pk),
        "date": entry.log_date,
        "amount_ml": entry.amount_ml,
        "drink": entry.drink,
        "drink_display": entry.get_drink_display(),
        "client_id": str(entry.client_id) if entry.client_id else None,
        # True only on a replay of a drink she has since removed: drop it locally.
        "removed": entry.is_deleted,
        "created_at": entry.created_at,
        "updated_at": entry.updated_at,
    }
    if editable is not None:
        body["editable"] = editable
    return body


_MESSAGES = {
    MealPhoto.ANALYSIS_NOT_RUN: "We could not recognise this meal. Tell us what you ate.",
    MealPhoto.ANALYSIS_CONSENT_REQUIRED: (
        "To recognise the food, your photo would be sent to an AI service. Allow this in your consent "
        "settings and try again, or tell us what you ate."
    ),
    MealPhoto.ANALYSIS_PENDING: "We are looking at your photo.",
    MealPhoto.ANALYSIS_FAILED: "We could not read this photo right now. Try again, or tell us what you ate.",
}
_GUESS = "We think this is the food below. Is this correct? Change anything that is wrong before you save."
_NO_FOOD = "We could not recognise any food in this photo. Tell us what you ate."


def analysis_body(photo: MealPhoto) -> dict:
    """The estimate as the app shows it: items, totals from the food tables,
    ``incomplete`` when anything is unknown, and what to tell her."""
    status = photo.analysis_status
    analysis = photo.analysis or {}
    items = analysis.get("items") or []
    if status == MealPhoto.ANALYSIS_DONE:
        message = _GUESS if items else _NO_FOOD
    else:
        message = _MESSAGES.get(status, _MESSAGES[MealPhoto.ANALYSIS_NOT_RUN])
    body = {
        "engine": photo.engine,
        "status": status,
        "model": analysis.get("model"),
        "analysed_at": analysis.get("analysed_at"),
        "message": message,
        **photo_analysis.summary(items),
        "can_retry": status in (MealPhoto.ANALYSIS_CONSENT_REQUIRED, MealPhoto.ANALYSIS_FAILED)
        and photo.status == MealPhoto.STATUS_AWAITING,
    }
    if status == MealPhoto.ANALYSIS_CONSENT_REQUIRED:
        body["code"] = "consent_required"
        body["consent_purpose"] = "ai_meal_recognition"
    return body


def photo_body(photo: MealPhoto) -> dict:
    analysis = analysis_body(photo)
    return {
        "id": str(photo.pk),
        "status": photo.status,
        "date": photo.log_date,
        "meal_slot": photo.meal_slot or None,
        "engine": photo.engine,
        "analysis": analysis,
        # Kept for the first app build: the matched foods, as names. ``analysis`` replaces it.
        "suggestions": photo.suggestions,
        "message": analysis["message"],
        "photo_kept": photo.photo_kept,
        "expires_at": photo.asset.expires_at if photo.status == MealPhoto.STATUS_AWAITING else None,
        "decided_at": photo.decided_at,
        "created_at": photo.created_at,
    }
