"""From "what is on the plate" to a nutrition total (Phase 14, MC-020).

The engine (``recognition``) names the foods and estimates grams. Everything
numeric after that happens here, from the food tables only:

1. each recognised name is searched through the same provider chain as her
   food search (South Asian dish table -> FatSecret -> USDA FDC -> local USDA
   SR28, Urdu words translated for the external ones); the first provider
   with a result that has a weight in grams wins, and its first result is the
   match (shown to her by name, so she can swap it);
2. the match's per-serving nutrients are scaled to the estimated grams exactly
   the way a logged entry is (``portion`` + ``scaled``, shared with
   ``services._apply_item``), so the estimate and the logged entry agree;
3. the totals add what is known. An item with no match, or a nutrient no table
   has, adds nothing and marks the totals ``incomplete``: a missing value is
   never counted as zero-good.

Nothing here writes an entry; ``services.confirm_photo`` does, on her word.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from momcare_platform.modules.pregnancy.nutrition import foods
from momcare_platform.modules.pregnancy.nutrition.models import NUTRIENT_FIELDS
from momcare_platform.modules.pregnancy.nutrition.recognition import DetectedItem

DISCLAIMER = (
    "Estimated from a photo -- check the foods and portions before you save. "
    "These are estimates, not measurements, and have not been reviewed by a dietitian."
)

ITEM_MATCHED = "matched"
ITEM_NOT_FOUND = "not_found"  # no food table knows this name
ITEM_UNRECOGNISED = "unrecognised"  # the engine could not tell what it is
ITEM_NEEDS_PORTION = "needs_portion"  # matched, but no usable weight estimate
ITEM_TYPED = "typed"  # her own words (estimate endpoint)

MAX_SERVINGS = Decimal("999")
_CENT = Decimal("0.01")


def dec(value) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value)).quantize(_CENT, rounding=ROUND_HALF_UP)


def gram_serving(food: foods.Food, serving_id: str | None = None) -> foods.Serving | None:
    """The serving a weight in grams is measured against: the one she named,
    else "100g", else the first with a known weight. None = no weight known."""
    if serving_id:
        serving = food.serving(serving_id)
        return serving if serving is not None and serving.grams else None
    by_id = {s.serving_id: s for s in food.servings}
    if by_id.get("100g") is not None and by_id["100g"].grams:
        return by_id["100g"]
    return next((s for s in food.servings if s.grams), None)


def servings_for_grams(serving: foods.Serving, grams) -> Decimal | None:
    """How many of ``serving`` make ``grams``, to the cent (the entry's own
    precision). None when the answer would not fit the entry."""
    if not serving.grams:
        return None
    count = (Decimal(str(grams)) / Decimal(str(serving.grams))).quantize(_CENT, rounding=ROUND_HALF_UP)
    if count <= 0 or count > MAX_SERVINGS:
        return None
    return count


def scaled(serving: foods.Serving, servings: Decimal) -> dict[str, Decimal | None]:
    """Per-serving nutrients x servings, rounded like a stored entry; unknown stays None."""
    out: dict[str, Decimal | None] = {}
    for field in NUTRIENT_FIELDS:
        per_serving = serving.nutrients.get(field)
        out[field] = dec(per_serving * float(servings)) if per_serving is not None else None
    return out


def _floats(nutrients: dict) -> dict:
    return {k: (float(v) if v is not None else None) for k, v in nutrients.items()}


def empty_nutrients() -> dict:
    return dict.fromkeys(NUTRIENT_FIELDS)


def totals(items: list[dict]) -> tuple[dict, bool]:
    """Sum of what is known per nutrient (None when no item knows it) and
    whether anything is missing (an unmatched item, or a nutrient some matched
    item lacks): then every total is a lower bound."""
    sums: dict[str, Decimal | None] = dict.fromkeys(NUTRIENT_FIELDS)
    incomplete = False
    for item in items:
        if item["status"] != ITEM_MATCHED:
            incomplete = True
            continue
        for field in NUTRIENT_FIELDS:
            value = item["nutrients"].get(field)
            if value is None:
                incomplete = True
                continue
            sums[field] = (sums[field] or Decimal(0)) + Decimal(str(value))
    return {k: (float(v) if v is not None else None) for k, v in sums.items()}, incomplete


def match_food(name: str) -> foods.Food | None:
    """The best table match for a recognised name, with a weight in grams.

    Asks the providers in her food search's order; a failing or empty provider
    hands over to the next (never raises). The first result is the match --
    a plain, visible choice she can change, not a hidden ranking."""
    query = name[:100]
    chain = foods.provider_chain()
    firsts: list[tuple[object, foods.Food]] = []
    for provider in chain:
        try:
            results = foods.ask(provider, query)
        except foods.ProviderUnavailable:
            continue
        if results:
            firsts.append((provider, results[0]))
            # A dish the table really has, or any other table's answer, ends the
            # search; a closest-recipe stand-in keeps looking for the real food.
            if not foods.is_nearest_recipe(results[0]):
                break
    # The real food (every word of the name) beats a closest-recipe stand-in.
    firsts.sort(
        key=lambda pf: 0 if foods.names_every_word(pf[1], query) and not foods.is_nearest_recipe(pf[1]) else 1
    )  # stable
    for provider, food in firsts:
        try:
            full = food if food.servings else provider.get(food.food_id)  # type: ignore[attr-defined]
        except foods.ProviderUnavailable:
            continue
        if full is not None and gram_serving(full) is not None:
            return full
    return None


def matched_item(
    *,
    name: str,
    food: foods.Food,
    serving: foods.Serving,
    grams,
    servings: Decimal | None = None,
    estimated_grams=None,
    confidence=None,
) -> dict:
    """One matched item. ``servings`` (her choice of portion) wins; else the
    count of servings that makes ``grams``; neither = ``needs_portion``."""
    if servings is None and grams is not None:
        servings = servings_for_grams(serving, grams)
    nutrients = scaled(serving, servings) if servings is not None else None
    return {
        "name": name,
        "estimated_grams": estimated_grams,
        "confidence": confidence,
        "status": ITEM_MATCHED if nutrients is not None else ITEM_NEEDS_PORTION,
        "matched_food": {
            "provider": food.provider,
            "food_id": food.food_id,
            "name": food.name,
            "serving_id": serving.serving_id,
            "serving_description": serving.description,
            "serving_grams": serving.grams,
        },
        "grams": round(float(grams), 1) if grams is not None else None,
        "servings": float(servings) if servings is not None else None,
        "nutrients": _floats(nutrients) if nutrients is not None else empty_nutrients(),
    }


def unmatched_item(*, name: str, status: str, grams=None, estimated_grams=None, confidence=None) -> dict:
    return {
        "name": name,
        "estimated_grams": estimated_grams,
        "confidence": confidence,
        "status": status,
        "matched_food": None,
        "grams": float(grams) if grams is not None else None,
        "servings": None,
        "nutrients": empty_nutrients(),
    }


def analyse_items(detected: list[DetectedItem]) -> list[dict]:
    """Detected items -> items with server-side nutrients (the engine's numbers
    other than grams and confidence are never read)."""
    out = []
    for item in detected:
        common: dict = {"estimated_grams": item.estimated_grams, "confidence": item.confidence}
        if not item.recognised:
            out.append(unmatched_item(name=item.name, status=ITEM_UNRECOGNISED, **common))
            continue
        food = match_food(item.name)
        if food is None:
            out.append(unmatched_item(name=item.name, status=ITEM_NOT_FOUND, grams=item.estimated_grams, **common))
            continue
        serving = gram_serving(food)
        if serving is None:  # match_food returns only foods with a weight; kept for the type checker
            out.append(unmatched_item(name=item.name, status=ITEM_NOT_FOUND, **common))
            continue
        # No usable weight estimate: matched, but she says how much (needs_portion).
        out.append(matched_item(name=item.name, food=food, serving=serving, grams=item.estimated_grams, **common))
    return out


def summary(items: list[dict]) -> dict:
    """The items plus their totals, as every photo response shows them."""
    total, incomplete = totals(items)
    return {
        "items": items,
        "totals": total,
        "incomplete": incomplete,
        "items_not_found": sum(1 for i in items if i["status"] != ITEM_MATCHED),
        "disclaimer": DISCLAIMER,
    }
