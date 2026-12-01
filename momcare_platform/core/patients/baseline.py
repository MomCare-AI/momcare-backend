"""Is her clinical baseline complete? (MC-004, Phase 8)

Until it is, her app's home says "visit your doctor to complete your profile",
and the patient detail carries the same flag for staff. The baseline is what
the risk model and the safety net need from the first visit (D20) plus what a
clinician needs to date and interpret the pregnancy:

- date of birth (age is a model input, D20);
- an EDD on the active pregnancy (gestational age is derived from it);
- gravida (obstetric history);
- blood group;
- a hemoglobin and a blood glucose value measured in this pregnancy (D20:
  compulsory at the first visit, carried forward until the next test).

Builder's call (Phase 8 design doc). Core must not import modules, so the
readings table is reached through ``apps.get_model``.
"""

from __future__ import annotations

from django.apps import apps

MESSAGE = "Visit your doctor to complete your profile."

ITEMS = {
    "date_of_birth": "Date of birth",
    "edd": "Due date (EDD)",
    "gravida": "Previous pregnancies (gravida)",
    "blood_group": "Blood group",
    "hemoglobin": "Hemoglobin test",
    "blood_glucose": "Blood glucose test",
}


def clinical_baseline(patient, pregnancy=None) -> dict:
    """``{"complete", "missing": [{"field", "label"}], "message"}`` for her
    active pregnancy (or ``pregnancy`` when given)."""
    if pregnancy is None:
        pregnancy = patient.pregnancies.filter(status="active").order_by("-created_at").first()
    missing = []
    if patient.date_of_birth is None:
        missing.append("date_of_birth")
    if not patient.blood_group:
        missing.append("blood_group")
    if pregnancy is None:
        missing += ["edd", "gravida", "hemoglobin", "blood_glucose"]
    else:
        if pregnancy.edd is None:
            missing.append("edd")
        if pregnancy.gravida is None:
            missing.append("gravida")
        readings = apps.get_model("monitoring", "VitalReading").objects.filter(pregnancy=pregnancy)
        if not readings.filter(hemoglobin__isnull=False).exists():
            missing.append("hemoglobin")
        if not readings.filter(blood_glucose__isnull=False).exists():
            missing.append("blood_glucose")
    ordered = [f for f in ITEMS if f in missing]
    return {
        "complete": not ordered,
        "missing": [{"field": f, "label": ITEMS[f]} for f in ordered],
        "message": None if not ordered else MESSAGE,
    }
