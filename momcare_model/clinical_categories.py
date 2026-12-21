"""The five clinical labels — display-only, never fed to the model.

The v1 model's nine inputs are raw numbers (``config.FEATURE_COLS``); none of
these labels reaches it, so they can be corrected without retraining. They
started as the training notebook's Phase 2.8 functions and were corrected on
21 Dec 2026, when a haemoglobin of 25 g/dL was labelled "Normal" next to a Low
risk. The one rule they now keep:

    A label never reads "Normal" for a value the safety net scores Medium or
    High.

So wherever the safety net draws a line, the label takes that line from
``momcare_model.safety_net`` (imported, never retyped): the pregnancy anaemia
cut-offs by trimester and the high haemoglobin line (WHO), the low blood
pressure lines, and the glucose lines for the time the sample was taken. The
other bands (Elevated, Stage 1, Bradycardia, Low Grade Fever ...) keep their
published names and may describe a value the net still calls Low: a label more
cautious than the risk is allowed, a reassuring one over a raised risk is not.
``tests/test_clinical_categories.py`` checks this over every value the
platform accepts.

Every function returns "" for a missing vital, never a guessed default.
Inputs are converted to ``float`` before comparison because production vitals
arrive as Django ``Decimal`` fields, and Python raises ``TypeError`` comparing
``Decimal`` to a bare ``float`` literal directly.

Labels stored on assessments written before 21 Dec 2026 may still read
"Prediabetes" or "Diabetes" (glucose); they are not rewritten.
"""

from __future__ import annotations

from momcare_model import safety_net

_SYSTOLIC = safety_net.PLATFORM_RULES["systolic_bp"]
_DIASTOLIC = safety_net.PLATFORM_RULES["diastolic_bp"]


def bp_category(systolic, diastolic) -> str:
    """ACC/AHA blood pressure categories, plus "Low" for the pregnancy low
    lines the safety net checks (systolic 90-99, diastolic below 57)."""
    if systolic is None or diastolic is None:
        return ""
    systolic, diastolic = float(systolic), float(diastolic)
    if systolic >= 180 or diastolic >= 120:
        return "Hypertensive Crisis"
    if systolic < _SYSTOLIC.severe_low:
        return "Hypotensive"
    if systolic >= 140 or diastolic >= 90:
        return "Stage 2"
    if systolic < _SYSTOLIC.normal_min or diastolic < _DIASTOLIC.normal_min:
        return "Low"
    if systolic >= 130 or diastolic >= 80:
        return "Stage 1"
    if systolic >= 120:
        return "Elevated"
    return "Normal"


def heart_rate_category(heart_rate) -> str:
    """American Heart Association heart-rate categories."""
    if heart_rate is None:
        return ""
    heart_rate = float(heart_rate)
    if heart_rate < 60:
        return "Bradycardia"
    if heart_rate > 100:
        return "Tachycardia"
    return "Normal"


def temperature_category(body_temp_f) -> str:
    """CDC/WHO temperature categories, degrees Fahrenheit."""
    if body_temp_f is None:
        return ""
    body_temp_f = float(body_temp_f)
    if body_temp_f < 95:
        return "Hypothermia"
    if body_temp_f < 97:
        return "Low"
    if body_temp_f < 99:
        return "Normal"
    if body_temp_f < 100.4:
        return "Low Grade Fever"
    return "Fever"


def glucose_category(blood_glucose, glucose_context=None) -> str:
    """Low / Normal / High against the safety net's normal range for when the
    sample was taken (fasting, 1 h or 2 h after a meal, random; unknown timing
    uses the random range, never the stricter fasting one). One reading is not
    a diagnosis, so the label never says "Diabetes"."""
    if blood_glucose is None:
        return ""
    blood_glucose = float(blood_glucose)
    metric = safety_net.GLUCOSE_METRIC_BY_CONTEXT.get(glucose_context or "unknown", "glucose_random")
    rule = safety_net.PLATFORM_RULES[metric]
    if blood_glucose < rule.normal_min:
        return "Low"
    if blood_glucose > rule.normal_max:
        return "High"
    return "Normal"


def hemoglobin_category(hemoglobin, gestational_weeks=None) -> str:
    """WHO 2024 pregnancy anaemia categories by trimester (Table 3), g/dL, and
    "High" above WHO's 16.0 g/dL line for women. Unknown gestational age uses
    the trimester 1/3 lines, like the safety net (the more sensitive ones)."""
    if hemoglobin is None:
        return ""
    hemoglobin = float(hemoglobin)
    if hemoglobin > safety_net.HB_HIGH_NORMAL_MAX:
        return "High"
    if hemoglobin < safety_net.HB_SEVERE:
        return "Severe Anemia"
    if safety_net.trimester(gestational_weeks) == 2:
        moderate_below, normal_from = 9.5, safety_net.HB_T2_NORMAL_MIN
    else:
        moderate_below, normal_from = 10.0, safety_net.HB_T1_T3_NORMAL_MIN
    if hemoglobin < moderate_below:
        return "Moderate Anemia"
    if hemoglobin < normal_from:
        return "Mild Anemia"
    return "Normal"


# The fixed band order and guideline citation for each category function above --
# every band always appears in a statistics response, even at 0%, in this order.
# Kept alongside the functions themselves so the two can never drift apart.
CATEGORY_BANDS = {
    "bp_category": {
        "guideline": "ACC/AHA Blood Pressure Guidelines; pregnancy low lines from the safety net (MEOWS, MEWS 2024)",
        "bands": ["Hypotensive", "Low", "Normal", "Elevated", "Stage 1", "Stage 2", "Hypertensive Crisis"],
    },
    "heart_rate_category": {
        "guideline": "American Heart Association Heart Rate Guidelines",
        "bands": ["Bradycardia", "Normal", "Tachycardia"],
    },
    "temperature_category": {
        "guideline": "CDC/WHO Temperature Guidelines",
        "bands": ["Hypothermia", "Low", "Normal", "Low Grade Fever", "Fever"],
    },
    "glucose_category": {
        "guideline": "Safety-net glucose ranges by sample timing (ADA 2026, WHO 2013)",
        "bands": ["Low", "Normal", "High"],
    },
    "hemoglobin_category": {
        "guideline": "WHO Pregnancy Anemia Guidelines (2024, by trimester); WHO high line for women",
        "bands": ["Severe Anemia", "Moderate Anemia", "Mild Anemia", "Normal", "High"],
    },
}


def categorize(vitals: dict, gestational_weeks=None) -> dict:
    """All five categories for one reading, keyed by RiskAssessment field name.

    ``vitals`` may carry ``glucose_context``; ``gestational_weeks`` picks the
    trimester's anaemia lines (None = unknown)."""
    return {
        "bp_category": bp_category(vitals.get("systolic_bp"), vitals.get("diastolic_bp")),
        "heart_rate_category": heart_rate_category(vitals.get("heart_rate")),
        "temperature_category": temperature_category(vitals.get("body_temp_f")),
        "glucose_category": glucose_category(vitals.get("blood_glucose"), vitals.get("glucose_context")),
        "hemoglobin_category": hemoglobin_category(vitals.get("hemoglobin"), gestational_weeks),
    }
