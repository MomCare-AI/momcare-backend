"""Her food log: entries, meal photos, the daily score and the weekly summary (Phase 14).

Rules in one place:

- She logs for **her** today or yesterday only (her location's calendar day,
  like medicine doses): a late "I forgot to log lunch" is fine, rewriting last
  week is not. Older days are read-only.
- Nutrients are looked up by the server at log time (``foods.provider_named``)
  and multiplied by her portion; nothing the app sends as a number is stored.
- A meal photo's suggestions are suggestions: entries exist only after she
  confirms, and the photo itself is kept only with her ``document_storage``
  consent (D22), otherwise its bytes go at once.
- ``week_summary`` is what the weekly care plan reads: counts and averages
  only -- no food names, notes or photos leave this module for the AI prompt.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common.obstetrics import calculate_gestational_age, trimester_for
from momcare_platform.core.media import services as media_services
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.patients.consents import has_consent
from momcare_platform.core.patients.models import CONSENT_DOCUMENT_STORAGE, Pregnancy
from momcare_platform.modules.pregnancy.nutrition import foods, recognition, scoring
from momcare_platform.modules.pregnancy.nutrition.conditions import conditions_for
from momcare_platform.modules.pregnancy.nutrition.models import NUTRIENT_FIELDS, MealEntry, MealPhoto
from momcare_platform.modules.pregnancy.nutrition.requirements import requirements_for
from momcare_platform.modules.pregnancy.shared import local_today

SUMMARY_DAYS = 7
MAX_RANGE_DAYS = 31


@dataclass
class NutritionError(Exception):
    """A refusal the API returns as ``status`` with ``detail`` (and ``code``)."""

    detail: str
    status: int = 400
    code: str = ""
    field: str = ""

    def __str__(self) -> str:
        return self.detail


def editable(pregnancy: Pregnancy, day: date) -> bool:
    today = local_today(pregnancy)
    return today - timedelta(days=1) <= day <= today


def _check_editable(pregnancy: Pregnancy, day: date) -> None:
    if not editable(pregnancy, day):
        raise NutritionError("Only today or yesterday can be changed.", field="date", code="day_not_editable")


def _dec(value: float | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _lookup(provider_name: str, food_id: str, serving_id: str | None):
    provider = foods.provider_named(provider_name)
    if provider is None:
        raise NutritionError("That food provider is not available.", field="provider", code="unknown_provider")
    try:
        food = provider.get(str(food_id))
    except foods.ProviderUnavailable:
        raise NutritionError(
            "Food search is not answering right now. Try again, or type the food.",
            status=503,
            code="food_provider_unavailable",
        ) from None
    if food is None:
        raise NutritionError("Food not found.", field="food_id", code="food_not_found")
    serving = food.serving(serving_id)
    if serving is None:
        raise NutritionError("That portion is not one of this food's servings.", field="serving_id")
    return food, serving


def _apply_item(entry: MealEntry, item: dict) -> None:
    """Fill ``entry`` from a validated item: a food from a provider, or her own words."""
    servings = Decimal(str(item.get("servings") or 1))
    entry.servings = servings
    if item.get("typed_name"):
        entry.provider = MealEntry.PROVIDER_NONE
        entry.food_ref = entry.serving_ref = entry.serving_description = ""
        entry.food_name = item["typed_name"]
        entry.serving_grams = None
        for field in NUTRIENT_FIELDS:
            setattr(entry, field, None)  # unknown, never 0
        return
    food, serving = _lookup(item["provider"], item["food_id"], item.get("serving_id"))
    entry.provider = food.provider
    entry.food_ref = food.food_id
    entry.serving_ref = serving.serving_id
    entry.food_name = food.name[:200]
    entry.serving_description = serving.description[:120]
    entry.serving_grams = _dec(serving.grams)
    for field in NUTRIENT_FIELDS:
        per_serving = serving.nutrients.get(field)
        setattr(entry, field, _dec(per_serving * float(servings)) if per_serving is not None else None)


def add_entry(
    pregnancy: Pregnancy, *, by, day: date, meal_slot: str, item: dict, source: str, photo=None
) -> MealEntry:
    _check_editable(pregnancy, day)
    patient = pregnancy.patient
    entry = MealEntry(
        organization_id=patient.organization_id,
        patient=patient,
        pregnancy=pregnancy,
        log_date=day,
        meal_slot=meal_slot,
        source=source,
        note=item.get("note") or "",
        photo=photo,
        logged_by=by,
    )
    _apply_item(entry, item)
    entry.save()
    return entry


def update_entry(entry: MealEntry, data: dict) -> MealEntry:
    _check_editable(entry.pregnancy, entry.log_date)
    if "meal_slot" in data:
        entry.meal_slot = data["meal_slot"]
    if "note" in data:
        entry.note = data["note"] or ""
    if "servings" in data or "serving_id" in data:
        if entry.provider == MealEntry.PROVIDER_NONE:
            _apply_item(entry, {"typed_name": entry.food_name, "servings": data.get("servings", entry.servings)})
        else:
            _apply_item(
                entry,
                {
                    "provider": entry.provider,
                    "food_id": entry.food_ref,
                    "serving_id": data.get("serving_id", entry.serving_ref),
                    "servings": data.get("servings", entry.servings),
                },
            )
    entry.save()
    return entry


def delete_entry(entry: MealEntry) -> None:
    _check_editable(entry.pregnancy, entry.log_date)
    entry.is_deleted = True
    entry.deleted_at = timezone.now()
    entry.save(update_fields=["is_deleted", "deleted_at", "updated_at"])


def live_entries(pregnancy: Pregnancy):
    return MealEntry.objects.filter(pregnancy=pregnancy, is_deleted=False)


# ── Scoring ──────────────────────────────────────────────────────────────────


def _age(pregnancy: Pregnancy, on: date) -> int | None:
    dob = pregnancy.patient.date_of_birth
    if not dob:
        return None
    return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))


def context_for(pregnancy: Pregnancy, day: date) -> dict:
    """What the requirements depend on: gestational age, age, conditions."""
    ga = calculate_gestational_age(pregnancy.edd, day) if pregnancy.edd else None
    found = conditions_for(pregnancy)
    return {
        "gestational_age": str(ga) if ga is not None else None,
        "gestational_weeks": ga.weeks if ga is not None else None,
        "trimester": trimester_for(ga),
        "age": _age(pregnancy, day),
        "conditions": found,
    }


def day_score(pregnancy: Pregnancy, day: date, *, entries=None, context: dict | None = None) -> dict:
    context = context or context_for(pregnancy, day)
    if entries is None:
        entries = list(live_entries(pregnancy).filter(log_date=day))
    names = tuple(sorted(context["conditions"]))
    reqs = requirements_for(age=context["age"], conditions=names)
    result = scoring.score_day(entries, reqs, conditions=names)
    return {"date": day, **result}


def days_scores(pregnancy: Pregnancy, start: date, end: date) -> list[dict]:
    """One score per day (one query for the entries; conditions read once)."""
    context = context_for(pregnancy, end)
    by_day: dict[date, list] = {}
    for entry in live_entries(pregnancy).filter(log_date__gte=start, log_date__lte=end):
        by_day.setdefault(entry.log_date, []).append(entry)
    days = []
    day = end
    while day >= start:
        days.append(day_score(pregnancy, day, entries=by_day.get(day, []), context=context))
        day -= timedelta(days=1)
    return days


def week_summary(pregnancy: Pregnancy, *, end: date | None = None) -> dict:
    """The last ``SUMMARY_DAYS`` complete days, as counts and averages only."""
    end = end or (local_today(pregnancy) - timedelta(days=1))
    start = end - timedelta(days=SUMMARY_DAYS - 1)
    days = days_scores(pregnancy, start, end)
    logged = [d for d in days if d["status"] == scoring.STATUS_SCORED]
    below: dict[str, int] = {}
    for d in logged:
        for c in d["components"]:
            if c["in_score"] and c["status"] in (scoring.BELOW, scoring.OVER, scoring.ABOVE_RANGE):
                below[c["nutrient"]] = below.get(c["nutrient"], 0) + 1
    scores = [d["score"] for d in logged if d["score"] is not None]
    return {
        "from": start,
        "to": end,
        "days": SUMMARY_DAYS,
        "days_logged": len(logged),
        "average_score": round(sum(scores) / len(scores)) if scores else None,
        "days_off_target": dict(sorted(below.items(), key=lambda kv: (-kv[1], kv[0]))),
        "entries_without_nutrients": sum(d["entries_without_nutrients"] for d in logged),
    }


_LABELS = {
    "protein_g": "protein",
    "iron_mg": "iron",
    "calcium_mg": "calcium",
    "fibre_g": "fibre",
    "carbohydrate_g": "carbohydrate",
    "sodium_mg": "sodium (over the limit)",
}


def summary_lines(summary: dict) -> list[str]:
    """The care-plan prompt's lines: counts and averages, no foods, no names."""
    days, logged = summary["days"], summary["days_logged"]
    if not logged:
        return [f"She logged no food in the last {days} days (no information: do not assume she eats well or badly)."]
    lines = [f"Days with food logged: {logged} of {days}."]
    if summary["average_score"] is not None:
        lines.append(f"Average daily Nutrition Score on those days: {summary['average_score']} out of 100.")
    for nutrient, count in summary["days_off_target"].items():
        lines.append(f"{_LABELS.get(nutrient, nutrient)}: off target on {count} of {logged} logged days.")
    if summary["entries_without_nutrients"]:
        lines.append(
            f"{summary['entries_without_nutrients']} logged food(s) had no nutrient data (the real intake may be higher)."
        )
    return lines


# ── Meal photos ──────────────────────────────────────────────────────────────


def store_photo(pregnancy: Pregnancy, upload, *, by, day: date, meal_slot: str = "") -> MealPhoto:
    """Check and store the photo (unattached, expires like a pre-fill upload),
    then ask the recognition engine. Raises ``UploadRejected`` (a 400)."""
    _check_editable(pregnancy, day)
    patient = pregnancy.patient
    engine = recognition.get_engine()
    with transaction.atomic():
        asset = media_services.store_upload(
            upload,
            category=MediaAsset.CATEGORY_MEAL_PHOTO,
            purpose=MediaAsset.PURPOSE_PREFILL,
            uploaded_by=by,
            patient=patient,
            owner=by,
            description="Meal photo",
        )
        with asset.file.open("rb") as handle:
            guesses = engine.recognise(handle.read())
        return MealPhoto.objects.create(
            organization_id=patient.organization_id,
            patient=patient,
            pregnancy=pregnancy,
            asset=asset,
            engine=engine.name,
            suggestions=[g.as_dict() for g in guesses],
            meal_slot=meal_slot,
            log_date=day,
            uploaded_by=by,
        )


def _photo_usable(photo: MealPhoto) -> bool:
    asset = photo.asset
    return asset.has_file and (asset.expires_at is None or asset.expires_at > timezone.now())


def confirm_photo(photo: MealPhoto, *, by, items: list[dict], meal_slot: str, day: date | None = None):
    """She says what she ate: the entries are written now, and the photo is
    kept (consent) or its bytes removed (no consent)."""
    if photo.status != MealPhoto.STATUS_AWAITING:
        raise NutritionError("This photo was already answered.", status=409, code="photo_already_decided")
    if not _photo_usable(photo):
        raise NutritionError("This photo has expired. Take it again.", status=409, code="photo_expired")
    day = day or photo.log_date
    pregnancy = photo.pregnancy
    with transaction.atomic():
        entries = [
            add_entry(
                pregnancy, by=by, day=day, meal_slot=meal_slot, item=item, source=MealEntry.SOURCE_PHOTO, photo=photo
            )
            for item in items
        ]
        keep = has_consent(photo.patient, CONSENT_DOCUMENT_STORAGE)
        if keep:
            media_services.attach(photo.asset, patient=photo.patient)
        else:
            media_services.discard(photo.asset, by=by)
        photo.status = MealPhoto.STATUS_CONFIRMED
        photo.photo_kept = keep
        photo.meal_slot = meal_slot
        photo.log_date = day
        photo.decided_at = timezone.now()
        photo.save(update_fields=["status", "photo_kept", "meal_slot", "log_date", "decided_at", "updated_at"])
    return photo, entries


def discard_photo(photo: MealPhoto, *, by) -> MealPhoto:
    if photo.status != MealPhoto.STATUS_AWAITING:
        raise NutritionError("This photo was already answered.", status=409, code="photo_already_decided")
    with transaction.atomic():
        if photo.asset.has_file:
            media_services.soft_delete(photo.asset, by=by, remove_now=True)
        photo.status = MealPhoto.STATUS_DISCARDED
        photo.decided_at = timezone.now()
        photo.save(update_fields=["status", "decided_at", "updated_at"])
    return photo
