"""Her water log (11 Dec 2026): drinks she logged, a day's total and a cited reference.

Rules in one place:

- The same day rule as her food log: she writes her today or yesterday only
  (``services.editable``); older days are read-only. A removal is a soft
  delete.
- Arithmetic only. A day's total sits beside a population reference
  (``requirements.water_reference``: IOM 2005, drinks only); nothing is scored,
  nothing raises an alert, nothing becomes a reading. A recorded chronic
  kidney disease hides the number ("ask your care team") -- fluids are her
  clinician's call there. After the birth the breastfeeding reference is
  opt-in: only once a postnatal visit recorded breastfeeding (``_lactating``).
- ``client_id`` makes an offline replay safe (``core/common/sync.py``): the
  same id twice is the stored drink, never a second one.
- A day above ``WATER_DAY_MAX_ML`` is refused as a typing slip. It is a guard,
  not a limit (two concurrent posts may pass it; harmless).
"""

from __future__ import annotations

from datetime import date, timedelta

from django.db.models import Count, Sum
from django.utils import timezone

from momcare_platform.core.common import sync
from momcare_platform.core.common.obstetrics import episode_phase
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.nutrition.models import WATER_DAY_MAX_ML, HydrationEntry
from momcare_platform.modules.pregnancy.nutrition.requirements import water_reference
from momcare_platform.modules.pregnancy.nutrition.services import NutritionError, _check_editable

# A postnatal visit's feeding answers that mean she is breastfeeding.
BREASTFEEDING_ANSWERS = ("exclusive_breastfeeding", "mixed")


def live(pregnancy: Pregnancy):
    return HydrationEntry.objects.filter(pregnancy=pregnancy, is_deleted=False)


def _day_total(pregnancy: Pregnancy, day: date, *, excluding=None) -> int:
    rows = live(pregnancy).filter(log_date=day)
    if excluding is not None:
        rows = rows.exclude(pk=excluding.pk)
    return rows.aggregate(total=Sum("amount_ml"))["total"] or 0


def _check_day_total(pregnancy: Pregnancy, day: date, amount: int, *, excluding=None) -> None:
    if _day_total(pregnancy, day, excluding=excluding) + amount > WATER_DAY_MAX_ML:
        raise NutritionError(
            f"That would make more than {WATER_DAY_MAX_ML} ml in one day. Please check the amount.",
            field="amount_ml",
            code="water_day_too_high",
        )


def add_drink(pregnancy: Pregnancy, *, by, day: date, amount_ml: int, drink: str, client_id=None):
    """The new drink, or the stored one for a replayed ``client_id``.
    Returns ``(entry, created)``."""
    if client_id is not None:
        existing = HydrationEntry.objects.filter(pregnancy=pregnancy, client_id=client_id).first()
        if existing is not None:
            return existing, False
    _check_editable(pregnancy, day)
    _check_day_total(pregnancy, day, amount_ml)
    patient = pregnancy.patient

    def create():
        return HydrationEntry.objects.create(
            organization_id=patient.organization_id,
            patient=patient,
            pregnancy=pregnancy,
            log_date=day,
            amount_ml=amount_ml,
            drink=drink,
            client_id=client_id,
            logged_by=by,
        )

    if client_id is None:
        return create(), True
    return sync.find_or_create(HydrationEntry, lookup={"pregnancy": pregnancy, "client_id": client_id}, create=create)


def update_drink(entry: HydrationEntry, data: dict) -> HydrationEntry:
    _check_editable(entry.pregnancy, entry.log_date)
    if "amount_ml" in data:
        _check_day_total(entry.pregnancy, entry.log_date, data["amount_ml"], excluding=entry)
        entry.amount_ml = data["amount_ml"]
    if "drink" in data:
        entry.drink = data["drink"]
    entry.save(update_fields=["amount_ml", "drink", "updated_at"])
    return entry


def delete_drink(entry: HydrationEntry) -> None:
    _check_editable(entry.pregnancy, entry.log_date)
    entry.is_deleted = True
    entry.deleted_at = timezone.now()
    entry.save(update_fields=["is_deleted", "deleted_at", "updated_at"])


def _lactating(pregnancy: Pregnancy) -> bool | None:
    """None before the birth. After it, True only when a clinician has SAID
    she is breastfeeding: her latest postnatal visit with a feeding answer
    recorded exclusive or mixed breastfeeding, and a baby was recorded as a
    live birth. Opt-in on purpose (11 Dec 2026 review): a baby's death after
    the birth record locks (72 h) is never written back to it, so "a live
    birth and no 'not breastfeeding'" would still show a bereaved mother a
    breastfeeding line. Anything else -- no visit yet, not breastfeeding, a
    stillbirth, an early neonatal death -- is False (the women's reference)."""
    from momcare_platform.modules.pregnancy.delivery import catalogue  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.delivery.models import Newborn  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit  # noqa: PLC0415

    birth = pregnancy.birth
    if birth is None:
        return None
    feeding = (
        ClinicalVisit.objects.filter(pregnancy=pregnancy, kind=ClinicalVisit.KIND_PNC)
        .exclude(breastfeeding="")
        .order_by("-visited_at")
        .values_list("breastfeeding", flat=True)
        .first()
    )
    if feeding not in BREASTFEEDING_ANSWERS:
        return False
    return Newborn.objects.filter(birth_record=birth, outcome=catalogue.OUTCOME_LIVE_BIRTH).exists()


def reference_for(pregnancy: Pregnancy) -> dict:
    return water_reference(
        phase=episode_phase(pregnancy.delivered_at),
        fluids_need_advice=pregnancy.chronic_kidney_disease == Pregnancy.YES,
        lactating=_lactating(pregnancy),
    )


def totals_by_day(entries, start: date, end: date) -> dict[date, dict]:
    """``{day: {"total_ml", "drinks"}}`` for ``entries`` (a queryset already
    scoped by the caller) between ``start`` and ``end``: one grouped query."""
    rows = (
        entries.filter(log_date__gte=start, log_date__lte=end)
        .values("log_date")
        .annotate(total=Sum("amount_ml"), drinks=Count("id"))
        .order_by()
    )
    return {row["log_date"]: {"total_ml": row["total"] or 0, "drinks": row["drinks"]} for row in rows}


def days_between(start: date, end: date) -> list[date]:
    """Newest first, like the staff food log."""
    out, day = [], end
    while day >= start:
        out.append(day)
        day -= timedelta(days=1)
    return out
