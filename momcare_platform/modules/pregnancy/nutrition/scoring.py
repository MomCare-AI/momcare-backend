"""The daily Nutrition Score: plain arithmetic a person can redo by hand (Phase 14).

For each scored nutrient (``requirements.requirements_for``):

- **reach** (protein, iron, calcium, fibre, carbohydrate):
  ``points = min(counted / target, 1)``.
- **limit** (sodium, only with hypertension): when the counted amount is over
  the limit, ``points = max(0, 1 - (counted - limit) / limit)``; otherwise the
  nutrient is *not measurable* and left out of the score (see below).
- **diabetes**: carbohydrate earns 0 points when it is above
  ``CARB_AMDR_MAX_PERCENT`` of the energy counted (4 kcal/g).

``score = round(100 * sum(weight * points) / sum(weight))`` over the nutrients
in the score.

**Missing data never reads as a good score.** Every counted amount is a lower
bound: a food she typed that no table knows, or a nutrient a table leaves
empty, adds nothing. So a reach nutrient can only look *worse* than the truth,
and a limit can only be proven *exceeded* -- "under the sodium limit" is never
claimed (home salt is in no table), which is why that case is left out of the
score rather than scored as full points. A day with nothing logged has no score
at all (``None``, "not logged"), never 0 and never 100.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

from momcare_platform.modules.pregnancy.nutrition.models import NUTRIENT_FIELDS
from momcare_platform.modules.pregnancy.nutrition.requirements import (
    CARB_AMDR_MAX_PERCENT,
    DIABETES,
    KCAL_PER_G_CARBOHYDRATE,
    KIND_LIMIT,
    Requirement,
)

STATUS_NOT_LOGGED = "not_logged"
STATUS_SCORED = "scored"

MET = "met"
BELOW = "below"
OVER = "over"
ABOVE_RANGE = "above_range"
NOT_MEASURABLE = "not_measurable"


def _value(entry, field: str) -> float | None:
    value = getattr(entry, field) if not isinstance(entry, dict) else entry.get(field)
    if value is None:
        return None
    return float(value) if isinstance(value, Decimal) else float(value)


def _round(value: float) -> float:
    return round(value, 1)


def score_day(entries: Iterable, requirements: list[Requirement], *, conditions: Iterable[str] = ()) -> dict:
    """The score for one day's entries (objects or dicts with the nutrient fields)."""
    entries = list(entries)
    conditions = frozenset(conditions)
    if not entries:
        return {
            "status": STATUS_NOT_LOGGED,
            "score": None,
            "complete": False,
            "entries_count": 0,
            "entries_without_nutrients": 0,
            "meals_logged": [],
            "components": [
                {
                    **r.as_dict(),
                    "counted": None,
                    "points": None,
                    "status": None,
                    "in_score": False,
                    "lower_bound": True,
                }
                for r in requirements
            ],
            "carbohydrate_share_of_energy": None,
            "explanation": "Nothing logged for this day, so there is no score.",
        }

    if not any(_has_any(e) for e in entries):
        # Review batch 50: only typed foods (no nutrient data) used to score
        # 0/100 with every nutrient "below" -- and the weekly care plan read
        # that as a week of undereating. No data is no score.
        return {
            "status": STATUS_SCORED,
            "score": None,
            "complete": False,
            "entries_count": len(entries),
            "entries_without_nutrients": len(entries),
            "meals_logged": sorted({(e.get("meal_slot") if isinstance(e, dict) else e.meal_slot) for e in entries}),
            "components": [
                {
                    **r.as_dict(),
                    "counted": None,
                    "points": None,
                    "status": None,
                    "in_score": False,
                    "lower_bound": True,
                }
                for r in requirements
            ],
            "carbohydrate_share_of_energy": None,
            "explanation": "None of the foods logged had nutrient data, so there is no score for this day.",
        }

    components = []
    weighted = 0.0
    total_weight = 0
    complete = True
    for req in requirements:
        known = [v for v in (_value(e, req.nutrient) for e in entries) if v is not None]
        missing = len(entries) - len(known)
        counted = sum(known)
        lower_bound = missing > 0
        complete = complete and not lower_bound
        in_score = True
        if req.kind == KIND_LIMIT:
            if counted > req.target:
                points = max(0.0, 1 - (counted - req.target) / req.target)
                status = OVER
            else:
                points, status, in_score = None, NOT_MEASURABLE, False
        else:
            points = min(counted / req.target, 1.0)
            status = MET if counted >= req.target else BELOW
        if req.nutrient == "carbohydrate_g" and DIABETES in conditions:
            share = carbohydrate_share(entries)
            if share is not None and share > CARB_AMDR_MAX_PERCENT:
                points, status = 0.0, ABOVE_RANGE
        if in_score:
            assert points is not None
            weighted += req.weight * points
            total_weight += req.weight
        components.append(
            {
                **req.as_dict(),
                "counted": _round(counted),
                "points": round(points, 3) if points is not None else None,
                "status": status,
                "in_score": in_score,
                "lower_bound": lower_bound,
            }
        )

    score = round(100 * weighted / total_weight) if total_weight else None
    without = sum(1 for e in entries if not _has_any(e))
    return {
        "status": STATUS_SCORED,
        "score": score,
        "complete": complete,
        "entries_count": len(entries),
        "entries_without_nutrients": without,
        "meals_logged": sorted({(e.get("meal_slot") if isinstance(e, dict) else e.meal_slot) for e in entries}),
        "components": components,
        "carbohydrate_share_of_energy": _maybe_round(carbohydrate_share(entries)),
        "explanation": _explain(score, complete, without),
    }


def _has_any(entry) -> bool:
    return any(_value(entry, f) is not None for f in NUTRIENT_FIELDS)


def _maybe_round(value: float | None) -> float | None:
    return _round(value) if value is not None else None


def carbohydrate_share(entries) -> float | None:
    """Carbohydrate as a % of energy, over the entries that know both (None if none do)."""
    carbs = energy = 0.0
    for e in entries:
        c, k = _value(e, "carbohydrate_g"), _value(e, "energy_kcal")
        if c is not None and k is not None:
            carbs += c
            energy += k
    if energy <= 0:
        return None
    return 100 * carbs * KCAL_PER_G_CARBOHYDRATE / energy


def _explain(score: int | None, complete: bool, without: int) -> str:
    parts = [f"Score {score} out of 100: each nutrient earns up to its weight, by how close she came to the target."]
    if without:
        parts.append(
            f"{without} food(s) had no nutrient data and count as nothing, so the real day may be better than this."
        )
    elif not complete:
        parts.append("Some nutrients were missing from a food table and count as nothing.")
    return " ".join(parts)
