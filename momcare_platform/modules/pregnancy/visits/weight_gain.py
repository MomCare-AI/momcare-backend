"""Gestational weight gain against the IOM 2009 ranges (Phase 16, design C2).

Source: Institute of Medicine and National Research Council. *Weight Gain
During Pregnancy: Reexamining the Guidelines.* Washington, DC: The National
Academies Press, 2009, **Table S-1** (new recommendations for total and rate
of weight gain during pregnancy, by pre-pregnancy BMI). Facts used with
citation. The BMI categories are the WHO cut-offs IOM itself uses; the lower
WHO 2004 Asian action points are **not** applied (an open question for the
obstetric review, master design section 9).

Singleton pregnancies (kg):

| Pre-pregnancy BMI     | Total gain | 2nd/3rd-trimester rate, kg/week, mean (range) |
|-----------------------|------------|-----------------------------------------------|
| Underweight (< 18.5)  | 12.5-18    | 0.51 (0.44-0.58)                               |
| Normal (18.5-24.9)    | 11.5-16    | 0.42 (0.35-0.50)                               |
| Overweight (25-29.9)  | 7-11.5     | 0.28 (0.23-0.33)                               |
| Obese (>= 30)         | 5-9        | 0.22 (0.17-0.27)                               |

Twins (provisional, total only): normal 17-25, overweight 14-23, obese 11-19;
IOM gives no range for underweight women with twins, and no weekly rates.

**Builder's call, labelled in every response**: the expected band at a given
week. IOM's calculations assume 0.5-2 kg gained over the first trimester; the
band rises in a straight line from 0 at conception to 0.5-2 kg at 13+0 weeks
(the shape the common IOM charts draw), then by the rate range per week. A
twin pregnancy has no weekly band, so its points are ``unknown``; its total
range is still shown. Each weight point is below / within / above / unknown --
display only, never an alert, never a risk input.

Not reviewed by an obstetrician.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from django.utils import timezone

from momcare_platform.core.common.obstetrics import body_mass_index, calculate_gestational_age

SOURCE = (
    "IOM/NRC. Weight Gain During Pregnancy: Reexamining the Guidelines. Washington, DC: National Academies "
    "Press, 2009. Table S-1."
)
BAND_CALL = (
    "Builder's call: the band rises in a straight line from 0 kg at conception to 0.5-2 kg at 13 weeks, "
    "then by IOM's weekly rate range. Twins have no weekly band (IOM gives totals only)."
)
CLINICAL_REVIEW = "Not reviewed by an obstetrician."

FIRST_TRIMESTER_WEEKS = 13
FIRST_TRIMESTER_GAIN = (Decimal("0.5"), Decimal("2.0"))

UNDERWEIGHT, NORMAL, OVERWEIGHT, OBESE = "underweight", "normal", "overweight", "obese"


@dataclass(frozen=True)
class Range:
    total_min: Decimal | None
    total_max: Decimal | None
    rate_mean: Decimal | None = None
    rate_min: Decimal | None = None
    rate_max: Decimal | None = None


SINGLETON = {
    UNDERWEIGHT: Range(Decimal("12.5"), Decimal("18"), Decimal("0.51"), Decimal("0.44"), Decimal("0.58")),
    NORMAL: Range(Decimal("11.5"), Decimal("16"), Decimal("0.42"), Decimal("0.35"), Decimal("0.50")),
    OVERWEIGHT: Range(Decimal("7"), Decimal("11.5"), Decimal("0.28"), Decimal("0.23"), Decimal("0.33")),
    OBESE: Range(Decimal("5"), Decimal("9"), Decimal("0.22"), Decimal("0.17"), Decimal("0.27")),
}
TWINS = {
    UNDERWEIGHT: None,  # IOM 2009 gives no range
    NORMAL: Range(Decimal("17"), Decimal("25")),
    OVERWEIGHT: Range(Decimal("14"), Decimal("23")),
    OBESE: Range(Decimal("11"), Decimal("19")),
}


def bmi_category(bmi: float | None) -> str | None:
    """WHO cut-offs, as IOM 2009 uses them."""
    if bmi is None:
        return None
    if bmi < 18.5:
        return UNDERWEIGHT
    if bmi < 25:
        return NORMAL
    if bmi < 30:
        return OVERWEIGHT
    return OBESE


def expected_band(range_: Range | None, gestational_days: int) -> tuple[Decimal, Decimal] | None:
    """Expected cumulative gain (min, max) at this many days of gestation, or
    None when there is no weekly basis (twins, an unknown category)."""
    if range_ is None or range_.rate_min is None or range_.rate_max is None:
        return None
    weeks = Decimal(gestational_days) / Decimal(7)
    low, high = FIRST_TRIMESTER_GAIN
    if weeks <= FIRST_TRIMESTER_WEEKS:
        fraction = weeks / Decimal(FIRST_TRIMESTER_WEEKS)
        return _kg(low * fraction), _kg(high * fraction)
    extra = weeks - FIRST_TRIMESTER_WEEKS
    return _kg(low + extra * range_.rate_min), _kg(high + extra * range_.rate_max)


def _kg(value: Decimal) -> Decimal:
    """One decimal, half up (a scale reads 0.1 kg)."""
    return value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def classify(gain: Decimal, band: tuple[Decimal, Decimal] | None) -> str:
    if band is None:
        return "unknown"
    low, high = band
    if gain < low:
        return "below"
    if gain > high:
        return "above"
    return "within"


def _dec(value) -> str | None:
    return None if value is None else f"{Decimal(value):f}"


def _range_payload(range_: Range | None) -> dict | None:
    if range_ is None:
        return None
    rate = (
        {"mean": _dec(range_.rate_mean), "min": _dec(range_.rate_min), "max": _dec(range_.rate_max)}
        if range_.rate_min is not None
        else None
    )
    return {"total_gain_kg": {"min": _dec(range_.total_min), "max": _dec(range_.total_max)}, "weekly_rate_kg": rate}


def weight_gain(pregnancy, visits) -> dict:
    """The chart for one pregnancy from its visits' weights (newest last)."""
    bmi = body_mass_index(pregnancy.height_cm, pregnancy.pre_pregnancy_weight_kg)
    category = bmi_category(bmi)
    twins = pregnancy.multiple_pregnancy == pregnancy.YES
    table = TWINS if twins else SINGLETON
    range_ = table.get(category) if category else None
    baseline = pregnancy.pre_pregnancy_weight_kg

    missing = []
    if pregnancy.height_cm is None:
        missing.append("height_cm")
    if baseline is None:
        missing.append("pre_pregnancy_weight_kg")
    if pregnancy.edd is None:
        missing.append("edd")

    points = []
    for visit in visits:
        if visit.weight_kg is None:
            continue
        day = timezone.localtime(visit.visited_at).date()
        age = calculate_gestational_age(pregnancy.edd, day) if pregnancy.edd else None
        gain = (Decimal(visit.weight_kg) - Decimal(baseline)) if baseline is not None else None
        band = expected_band(range_, age.total_days) if age is not None else None
        points.append(
            {
                "visit_id": str(visit.pk),
                "visited_at": visit.visited_at,
                "gestational_age_weeks": age.weeks if age else None,
                "gestational_age_days": age.days if age else None,
                "weight_kg": _dec(visit.weight_kg),
                "gain_kg": _dec(gain),
                "expected_min_kg": _dec(band[0]) if band else None,
                "expected_max_kg": _dec(band[1]) if band else None,
                "status": classify(gain, band) if gain is not None else "unknown",
            }
        )

    return {
        "pregnancy_id": str(pregnancy.pk),
        "height_cm": _dec(pregnancy.height_cm),
        "pre_pregnancy_weight_kg": _dec(baseline),
        "pre_pregnancy_weight_source": pregnancy.pre_pregnancy_weight_source or None,
        "bmi": bmi,
        "bmi_category": category,
        "multiple_pregnancy": twins,
        "basis": "twins" if twins else "singleton",
        "recommendation": _range_payload(range_),
        "first_trimester_gain_kg": {"min": _dec(FIRST_TRIMESTER_GAIN[0]), "max": _dec(FIRST_TRIMESTER_GAIN[1])},
        "missing": missing,
        "points": points,
        "latest_status": points[-1]["status"] if points else None,
        "affects_risk_score": False,
        "sources": [SOURCE],
        "builder_calls": [BAND_CALL],
        "clinical_review": CLINICAL_REVIEW,
    }
