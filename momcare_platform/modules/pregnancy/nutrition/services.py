"""Her food log: entries, meal photos, the daily score and the weekly summary (Phase 14).

Rules in one place:

- She logs for **her** today or yesterday only (her location's calendar day,
  like medicine doses): a late "I forgot to log lunch" is fine, rewriting last
  week is not. Older days are read-only.
- Nutrients are looked up by the server at log time (``foods.provider_named``)
  and multiplied by her portion; nothing the app sends as a number is stored.
- A meal photo's analysis is an estimate: entries exist only after she
  confirms, and the photo itself is kept only with her ``document_storage``
  consent (D22), otherwise its bytes go at once. An external engine (the AI
  vision model) sees the photo only with her ``ai_meal_recognition`` consent;
  its answer is names and grams, the nutrients come from the food tables.
- ``week_summary`` is what the weekly care plan reads: counts and averages
  only -- no food names, notes or photos leave this module for the AI prompt.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from momcare_platform.core.ai.models import AIUsageEvent
from momcare_platform.core.ai.usage import ai_usage
from momcare_platform.core.billing import plus
from momcare_platform.core.common import sync
from momcare_platform.core.common.gating import feature_enabled
from momcare_platform.core.common.obstetrics import calculate_gestational_age, trimester_for
from momcare_platform.core.common.tasks import enqueue
from momcare_platform.core.media import services as media_services
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.patients.consents import has_consent
from momcare_platform.core.patients.models import CONSENT_AI_MEAL_RECOGNITION, CONSENT_DOCUMENT_STORAGE, Pregnancy
from momcare_platform.modules.pregnancy.nutrition import foods, photo_analysis, recognition, scoring
from momcare_platform.modules.pregnancy.nutrition.conditions import conditions_for
from momcare_platform.modules.pregnancy.nutrition.models import NUTRIENT_FIELDS, MealEntry, MealPhoto
from momcare_platform.modules.pregnancy.nutrition.requirements import requirements_for
from momcare_platform.modules.pregnancy.shared import local_today

logger = logging.getLogger(__name__)

SUMMARY_DAYS = 7
MAX_RANGE_DAYS = 31


@dataclass
class NutritionError(Exception):
    """A refusal the API returns as ``status`` with ``detail`` (and ``code``)."""

    detail: str
    status: int = 400
    code: str = ""
    field: str = ""
    extra: dict | None = None

    def __str__(self) -> str:
        return self.detail


def episode_open(pregnancy: Pregnancy) -> bool:
    """Her log is written only while she is enrolled (D18): an active episode on
    an active record. Review batch 43: edits, drinks and photo confirms reached
    a discharged episode through the row's own id."""
    return pregnancy.status == Pregnancy.STATUS_ACTIVE and pregnancy.patient.is_active


def _check_episode_open(pregnancy: Pregnancy) -> None:
    if not episode_open(pregnancy):
        raise NutritionError(
            "This pregnancy's care has ended; the log can no longer be changed.",
            status=403,
            code="enrolment_required",
        )


def editable(pregnancy: Pregnancy, day: date) -> bool:
    if not episode_open(pregnancy):
        return False
    today = local_today(pregnancy)
    return today - timedelta(days=1) <= day <= today


def _check_editable(pregnancy: Pregnancy, day: date) -> None:
    _check_episode_open(pregnancy)
    if not editable(pregnancy, day):
        raise NutritionError("Only today or yesterday can be changed.", field="date", code="day_not_editable")


_dec = photo_analysis.dec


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


def _portion(item: dict):
    """The food, the serving and how many of it, for a validated provider item.

    ``grams`` (a meal-photo estimate she accepted or corrected) is measured
    against the serving she named, else the food's 100 g (or first weighed)
    serving -- the same rule as the photo estimate, so the logged entry and
    the estimate she saw agree."""
    if item.get("grams") is None:
        food, serving = _lookup(item["provider"], item["food_id"], item.get("serving_id"))
        return food, serving, Decimal(str(item.get("servings") or 1))
    food, _ = _lookup(item["provider"], item["food_id"], item.get("serving_id"))
    serving = photo_analysis.gram_serving(food, item.get("serving_id"))
    count = photo_analysis.servings_for_grams(serving, item["grams"]) if serving is not None else None
    if serving is None or count is None:
        raise NutritionError(
            "This food has no weight in grams for that portion; choose a serving instead.",
            field="grams",
            code="no_gram_weight",
        )
    return food, serving, count


def _apply_item(entry: MealEntry, item: dict) -> None:
    """Fill ``entry`` from a validated item: a food from a provider, or her own words."""
    if item.get("typed_name"):
        grams = item.get("grams")
        entry.servings = Decimal(str(item.get("servings") or 1))
        entry.provider = MealEntry.PROVIDER_NONE
        entry.food_ref = entry.serving_ref = ""
        entry.food_name = item["typed_name"]
        entry.serving_grams = _dec(grams)
        entry.serving_description = f"{Decimal(str(grams)).normalize():f} g" if grams is not None else ""
        for field in NUTRIENT_FIELDS:
            setattr(entry, field, None)  # unknown, never 0
        return
    food, serving, servings = _portion(item)
    entry.servings = servings
    entry.provider = food.provider
    entry.food_ref = food.food_id
    entry.serving_ref = serving.serving_id
    entry.food_name = food.name[:200]
    entry.serving_description = serving.description[:120]
    entry.serving_grams = _dec(serving.grams)
    for field, value in photo_analysis.scaled(serving, servings).items():
        setattr(entry, field, value)


def log_food(
    pregnancy: Pregnancy, *, by, day: date, meal_slot: str, item: dict, source: str, client_id=None
) -> tuple[MealEntry, bool]:
    """Her app's food entry: ``add_entry``, or for a replayed ``client_id`` the
    stored one (even after the day closed or she removed it), before any check.
    Returns ``(entry, created)``."""
    if client_id is None:
        return add_entry(pregnancy, by=by, day=day, meal_slot=meal_slot, item=item, source=source), True
    existing = MealEntry.objects.filter(pregnancy=pregnancy, client_id=client_id).first()
    if existing is not None:
        return existing, False
    return sync.find_or_create(
        MealEntry,
        lookup={"pregnancy": pregnancy, "client_id": client_id},
        create=lambda: add_entry(
            pregnancy, by=by, day=day, meal_slot=meal_slot, item=item, source=source, client_id=client_id
        ),
    )


def add_entry(
    pregnancy: Pregnancy, *, by, day: date, meal_slot: str, item: dict, source: str, photo=None, client_id=None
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
        client_id=client_id,
    )
    _apply_item(entry, item)
    entry.save()
    return entry


@transaction.atomic
def update_entry(entry: MealEntry, data: dict) -> MealEntry:
    # Locked and re-read: saved over a concurrent delete, the stale copy wrote
    # is_deleted back and the entry she had just removed reappeared.
    pregnancy = entry.pregnancy
    entry = MealEntry.objects.select_for_update().get(pk=entry.pk)
    if entry.is_deleted:
        raise NutritionError("This entry was removed.", status=404, code="not_found")
    entry.pregnancy = pregnancy
    _check_editable(entry.pregnancy, entry.log_date)
    if "meal_slot" in data:
        entry.meal_slot = data["meal_slot"]
    if "note" in data:
        entry.note = data["note"] or ""
    if "servings" in data or "serving_id" in data:
        if entry.provider == MealEntry.PROVIDER_NONE:
            _apply_item(
                entry,
                {
                    "typed_name": entry.food_name,
                    "servings": data.get("servings", entry.servings),
                    "grams": entry.serving_grams,
                },
            )
        else:
            if "servings" not in data and data.get("serving_id", entry.serving_ref) != entry.serving_ref:
                # Review batch 54: the old count was kept for the new portion, so
                # 150 g of rice (1.5 x 100 g) became 1.5 cups, about 297 g.
                raise NutritionError(
                    "Say how many of the new portion she had (servings).", code="servings_required", field="servings"
                )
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
    # Frozen at the birth (Phase 18; review batch 50: a score after it read
    # "42w5d", trimester 3, still counting up).
    delivered_on = pregnancy.delivered_on
    on = min(day, delivered_on) if delivered_on is not None else day
    ga = calculate_gestational_age(pregnancy.edd, on) if pregnancy.edd else None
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


SCAN_WINDOW = timedelta(hours=24)
# A scan still running after this long was lost: it must not cost her the day.
SCAN_LOST_AFTER = timedelta(minutes=15)


def scan_allowance(user, plan: str) -> plus.Allowance:
    """Her day of meal scans (a rolling 24 hours): the photos the AI looked at,
    or is looking at now. One that failed or found no food gave her nothing, so
    it is not counted; nor is one waiting for her consent."""
    now = timezone.now()
    looked_at = (Q(analysis_status=MealPhoto.ANALYSIS_DONE) & ~Q(analysis__items=[])) | Q(
        analysis_status=MealPhoto.ANALYSIS_PENDING, updated_at__gt=now - SCAN_LOST_AFTER
    )
    times = list(
        MealPhoto.objects.filter(looked_at, patient__user=user, created_at__gt=now - SCAN_WINDOW)
        .order_by("-created_at")
        .values_list("created_at", flat=True)
    )
    limit = plus.daily_limit(plus.FEATURE_MEAL_SCAN, plan)
    resets_at = times[limit - 1] + SCAN_WINDOW if len(times) >= limit > 0 else None
    return plus.Allowance(limit=limit, used=len(times), resets_at=resets_at)


def _check_scans_left(user) -> None:
    """Refuse (429) once her day's scans are used. Called inside the
    transaction that marks the photo as being looked at: two uploads at once
    take turns, so both cannot use the last one."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"meal-scan:{user.pk}"])
    status = plus.plus_for(user)
    today = scan_allowance(user, status.plan)
    if today.left == 0:
        raise NutritionError(
            plus.REFUSALS[plus.FEATURE_MEAL_SCAN],
            status=429,
            code=plus.LIMIT_REACHED,
            extra=plus.refusal(plus.FEATURE_MEAL_SCAN, today, status),
        )


def store_photo(pregnancy: Pregnancy, upload, *, by, day: date, meal_slot: str = "") -> MealPhoto:
    """Check and store the photo (unattached, expires like a pre-fill upload),
    then ask for its analysis. Raises ``UploadRejected`` (a 400), or a 429
    before anything is stored when her day's scans are used."""
    _check_editable(pregnancy, day)
    patient = pregnancy.patient
    engine = recognition.get_engine()
    will_scan = engine.name != recognition.NoGuessEngine.name and _may_send(patient, engine)
    with transaction.atomic():
        if will_scan:
            _check_scans_left(by)
        asset = media_services.store_upload(
            upload,
            category=MediaAsset.CATEGORY_MEAL_PHOTO,
            purpose=MediaAsset.PURPOSE_PREFILL,
            uploaded_by=by,
            patient=patient,
            owner=by,
            description="Meal photo",
        )
        photo = MealPhoto.objects.create(
            organization_id=patient.organization_id,
            patient=patient,
            pregnancy=pregnancy,
            asset=asset,
            engine=engine.name,
            meal_slot=meal_slot,
            log_date=day,
            uploaded_by=by,
            analysis_status=MealPhoto.ANALYSIS_PENDING if will_scan else MealPhoto.ANALYSIS_NOT_RUN,
        )
    request_analysis(photo, engine=engine)
    return photo


def _may_send(patient, engine) -> bool:
    """An engine that sends the photo out of the platform runs only with her
    ``ai_meal_recognition`` consent (D22: never asked = no)."""
    return not engine.external or has_consent(patient, CONSENT_AI_MEAL_RECOGNITION)


def _set_analysis(photo: MealPhoto, status: str, analysis: dict | None = None) -> None:
    photo.analysis_status = status
    photo.analysis = analysis or {}
    photo.suggestions = [
        {
            "food_code": item["matched_food"]["food_id"] if item["matched_food"]["provider"] == "local" else None,
            "provider": item["matched_food"]["provider"],
            "food_id": item["matched_food"]["food_id"],
            "name": item["matched_food"]["name"],
            "confidence": item["confidence"],
        }
        for item in photo.analysis.get("items", [])
        if item.get("matched_food")
    ]
    photo.save(update_fields=["engine", "analysis_status", "analysis", "suggestions", "updated_at"])


def request_analysis(photo: MealPhoto, *, engine=None) -> MealPhoto:
    """Start the photo's analysis: nothing to do (engine ``none``), wait for
    her consent, or run it -- on the ``ai`` queue with a broker, inline without
    (the upload then answers with the result)."""
    from momcare_platform.modules.pregnancy.nutrition.tasks import analyse_meal_photo_task  # noqa: PLC0415

    engine = engine or recognition.get_engine()
    photo.engine = engine.name
    if engine.name == recognition.NoGuessEngine.name:
        _set_analysis(photo, MealPhoto.ANALYSIS_NOT_RUN)
        return photo
    if not _may_send(photo.patient, engine):
        _set_analysis(photo, MealPhoto.ANALYSIS_CONSENT_REQUIRED)
        return photo
    _set_analysis(photo, MealPhoto.ANALYSIS_PENDING)
    enqueue(analyse_meal_photo_task, str(photo.pk), inline=lambda: analyse_photo(photo))
    return photo


def analyse_photo(photo: MealPhoto) -> MealPhoto:
    """Run the engine on the stored photo and look every item up in the food
    tables. Never raises: any failure is ``analysis_status = failed`` with
    nothing logged and nothing guessed."""
    if photo.status != MealPhoto.STATUS_AWAITING or photo.analysis_status != MealPhoto.ANALYSIS_PENDING:
        return photo
    engine = recognition.get_engine()
    photo.engine = engine.name
    # Checked again here: consent may have been withdrawn while it was queued.
    if not _may_send(photo.patient, engine):
        _set_analysis(photo, MealPhoto.ANALYSIS_CONSENT_REQUIRED)
        return photo
    asset = photo.asset
    if not _photo_usable(photo) or not asset.mime_type.startswith("image/"):
        _set_analysis(photo, MealPhoto.ANALYSIS_FAILED, {"failure": "not_a_usable_photo"})
        return photo
    # Phase 16: switched off for her hospital while it was queued -- nothing is sent.
    if not feature_enabled("meal_photo_ai", photo.organization_id):
        _set_analysis(photo, MealPhoto.ANALYSIS_NOT_RUN)
        return photo
    try:
        with asset.file.open("rb") as handle:
            image = handle.read()
        with ai_usage(AIUsageEvent.FEATURE_MEAL_PHOTO, organization_id=photo.organization_id):
            detected = engine.recognise(image, asset.mime_type)
        items = photo_analysis.analyse_items(detected)
    except recognition.RecognitionFailed as exc:
        logger.warning("Meal photo %s: recognition failed (%s)", photo.pk, exc)
        _set_analysis(photo, MealPhoto.ANALYSIS_FAILED, {"failure": "recognition_failed"})
        return photo
    except Exception as exc:  # noqa: BLE001 - an estimate must never become a 500
        logger.warning("Meal photo %s: analysis failed (%s)", photo.pk, type(exc).__name__)
        _set_analysis(photo, MealPhoto.ANALYSIS_FAILED, {"failure": "error"})
        return photo
    analysis = {"items": items, "analysed_at": timezone.now().isoformat()}
    if engine.external:
        analysis["model"] = recognition.vision_model()
    _set_analysis(photo, MealPhoto.ANALYSIS_DONE, analysis)
    return photo


def rerun_analysis(photo: MealPhoto) -> MealPhoto:
    """Try again after she gave consent, or after a failure. Locked like
    confirm and discard: a retry racing her confirm re-opened the analysis of
    a photo already answered."""
    with transaction.atomic():
        photo = _locked_awaiting(photo)
        _check_episode_open(photo.pregnancy)  # no AI call for an ended episode
        return _rerun_locked(photo)


def _rerun_locked(photo: MealPhoto) -> MealPhoto:
    if photo.analysis_status not in (MealPhoto.ANALYSIS_CONSENT_REQUIRED, MealPhoto.ANALYSIS_FAILED):
        raise NutritionError("This photo's analysis cannot be run again.", status=409, code="analysis_not_rerunnable")
    if not _photo_usable(photo):
        raise NutritionError("This photo has expired. Take it again.", status=409, code="photo_expired")
    engine = recognition.get_engine()
    if engine.name != recognition.NoGuessEngine.name and _may_send(photo.patient, engine):
        _check_scans_left(photo.uploaded_by)
    return request_analysis(photo, engine=engine)


def estimate_items(items: list[dict]) -> dict:
    """Her edited list (swap a food, change grams, remove, add) -> per-item
    nutrients and totals, computed exactly as confirm will log them. Nothing
    is saved. A typed food stays without nutrients (the totals say so)."""
    out = []
    for item in items:
        if item.get("typed_name"):
            out.append(
                photo_analysis.unmatched_item(
                    name=item["typed_name"], status=photo_analysis.ITEM_TYPED, grams=item.get("grams")
                )
            )
            continue
        food, serving, servings = _portion(item)
        grams = item.get("grams")
        if grams is None and serving.grams:
            grams = Decimal(str(serving.grams)) * servings
        out.append(
            photo_analysis.matched_item(name=food.name, food=food, serving=serving, grams=grams, servings=servings)
        )
    return photo_analysis.summary(out)


def _photo_usable(photo: MealPhoto) -> bool:
    asset = photo.asset
    return asset.has_file and (asset.expires_at is None or asset.expires_at > timezone.now())


def _locked_awaiting(photo: MealPhoto) -> MealPhoto:
    """The photo re-read under a row lock; 409 unless it still awaits her answer."""
    locked = (
        MealPhoto.objects.select_for_update(of=("self",))
        .select_related("asset", "pregnancy", "patient")
        .get(pk=photo.pk)
    )
    if locked.status != MealPhoto.STATUS_AWAITING:
        raise NutritionError("This photo was already answered.", status=409, code="photo_already_decided")
    return locked


def confirm_photo(photo: MealPhoto, *, by, items: list[dict], meal_slot: str, day: date | None = None):
    """She says what she ate: the entries are written now, and the photo is
    kept (consent) or its bytes removed (no consent)."""
    with transaction.atomic():
        # Row lock, then the status check: two confirms at once (a double tap,
        # an offline retry) both passed an unlocked check and logged the meal twice.
        photo = _locked_awaiting(photo)
        _check_episode_open(photo.pregnancy)
        if not _photo_usable(photo):
            raise NutritionError("This photo has expired. Take it again.", status=409, code="photo_expired")
        day = day or photo.log_date
        pregnancy = photo.pregnancy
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
    with transaction.atomic():
        photo = _locked_awaiting(photo)
        if photo.asset.has_file:
            media_services.soft_delete(photo.asset, by=by, remove_now=True)
        photo.status = MealPhoto.STATUS_DISCARDED
        photo.decided_at = timezone.now()
        photo.save(update_fields=["status", "decided_at", "updated_at"])
    return photo
