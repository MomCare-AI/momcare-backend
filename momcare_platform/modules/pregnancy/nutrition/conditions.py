"""Which conditions change her score -- read only from what her clinicians recorded (Phase 14).

She never sets her own condition. Each one has a single, stated rule:

- **anaemia**: her latest *measured* haemoglobin in this pregnancy (any
  reading that carries one: manual, band, or a verified lab report -- Hb is
  carried forward until the next test, the Phase 3 rule) is below the WHO
  line for her trimester. The line is imported from
  ``momcare_model.safety_net.platform_rule("hemoglobin", weeks)`` (WHO 2024,
  Table 3), never retyped.
- **hypertension**: ``Pregnancy.chronic_hypertension == "yes"``, or her latest
  reading with a blood pressure is at or above the safety net's high line
  (systolic > 139 or diastolic > 89, i.e. >= 140/90, ACOG PB 222).
- **diabetes**: ``Pregnancy.diabetes == "yes"`` only. One high glucose
  reading is not a diagnosis (fasting, random and post-meal lines differ, and
  GDM is diagnosed by an OGTT), so readings alone never turn it on.

Each condition is returned with the evidence used (value and when), so a
clinician can see why the score weighs what it weighs.
"""

from __future__ import annotations

from momcare_model.safety_net import platform_rule
from momcare_platform.core.common.obstetrics import calculate_gestational_age
from momcare_platform.core.common.ordering import NEWEST_FIRST
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.nutrition.requirements import ANAEMIA, DIABETES, HYPERTENSION


def _weeks(pregnancy: Pregnancy) -> int | None:
    ga = calculate_gestational_age(pregnancy.edd) if pregnancy.edd else None
    return ga.weeks if ga is not None else None


def _number(value) -> float | None:
    return float(value) if value is not None else None


def conditions_for(pregnancy: Pregnancy) -> dict[str, dict]:
    """{condition: evidence} for the conditions she has now (empty = none)."""
    from momcare_platform.modules.pregnancy.vitals.models import VitalReading  # noqa: PLC0415

    found: dict[str, dict] = {}
    readings = VitalReading.objects.filter(pregnancy=pregnancy)

    hb = (
        readings.filter(hemoglobin__isnull=False)
        .order_by(*NEWEST_FIRST)
        .values("hemoglobin", "recorded_at", "source")
        .first()
    )
    # The queries filter out NULLs; ``_number`` keeps an absent value absent.
    hb_value = _number(hb["hemoglobin"]) if hb else None
    if hb is not None and hb_value is not None:
        line = platform_rule("hemoglobin", _weeks(pregnancy)).normal_min
        if line is not None and hb_value < line:
            found[ANAEMIA] = {
                "rule": f"latest haemoglobin below {line} g/dL (WHO 2024, by trimester)",
                "value": hb_value,
                "recorded_at": hb["recorded_at"],
            }

    if pregnancy.chronic_hypertension == Pregnancy.YES:
        found[HYPERTENSION] = {"rule": "chronic hypertension recorded on the pregnancy", "value": None}
    else:
        bp = (
            readings.filter(systolic_bp__isnull=False, diastolic_bp__isnull=False)
            .order_by(*NEWEST_FIRST)
            .values("systolic_bp", "diastolic_bp", "recorded_at")
            .first()
        )
        sys_max = platform_rule("systolic_bp").normal_max
        dia_max = platform_rule("diastolic_bp").normal_max
        systolic = _number(bp["systolic_bp"]) if bp else None
        diastolic = _number(bp["diastolic_bp"]) if bp else None
        if (
            bp is not None
            and systolic is not None
            and diastolic is not None
            and sys_max is not None
            and dia_max is not None
            and (systolic > sys_max or diastolic > dia_max)
        ):
            found[HYPERTENSION] = {
                "rule": f"latest blood pressure above {sys_max}/{dia_max} mmHg",
                "value": f"{systolic:.0f}/{diastolic:.0f}",
                "recorded_at": bp["recorded_at"],
            }

    if pregnancy.diabetes == Pregnancy.YES:
        found[DIABETES] = {"rule": "diabetes recorded on the pregnancy by her clinician", "value": None}
    return found
