"""The patient-list export: one row per patient in scope (PHI).

Only a hospital administrator may ask for it (``api/views.py``) and every
request and download is audited. The columns are the minimum a roster needs:
no national ID, address, clinical notes or readings.

Three queries whatever the number of patients: the patients, their active
pregnancies with the care team, and each pregnancy's standing risk level.
"""

from __future__ import annotations

from django.db.models import F

from momcare_platform.core.common.obstetrics import calculate_gestational_age
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.reports.executive import patients
from momcare_platform.modules.pregnancy.reports.scope import ReportScope
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment

HEADER = [
    "MRN",
    "First name",
    "Last name",
    "Date of birth",
    "Phone",
    "Location",
    "Patient active",
    "Pregnancy status",
    "EDD",
    "Gestational age",
    "Current risk level",
    "Provider",
    "Nurse",
    "Care manager",
    "Last reading at",
]


def _name(staff) -> str:
    return staff.user.get_full_name() if staff is not None else ""


def patient_rows(scope: ReportScope, *, today) -> list[list[str]]:
    people = list(patients(scope).select_related("location").order_by("last_name", "first_name", "pk"))
    ids = [p.pk for p in people]
    current = {
        preg.patient_id: preg
        for preg in Pregnancy.objects.filter(patient_id__in=ids, status=Pregnancy.STATUS_ACTIVE).select_related(
            "provider__user", "nurse__user", "care_manager__user", "birth_record"
        )
    }
    levels = dict(
        RiskAssessment.objects.filter(pregnancy_id__in=[p.pk for p in current.values()])
        .order_by("pregnancy_id", F("reading__recorded_at").desc(nulls_last=True), "-assessed_at")
        .distinct("pregnancy_id")
        .values_list("pregnancy_id", "final_risk_level")
    )
    rows = []
    for person in people:
        preg = current.get(person.pk)
        age = calculate_gestational_age(preg.edd, preg.delivered_on or today) if preg is not None else None
        rows.append(
            [
                person.mrn or "",
                person.first_name,
                person.last_name,
                person.date_of_birth.isoformat() if person.date_of_birth else "",
                person.phone,
                person.location.name if person.location_id else "",
                "yes" if person.is_active else "no",
                preg.status if preg else "",
                preg.edd.isoformat() if preg and preg.edd else "",
                f"{age.weeks}w {age.days}d" if age else "",
                levels.get(preg.pk, "") if preg else "",
                _name(preg.provider) if preg else "",
                _name(preg.nurse) if preg else "",
                _name(preg.care_manager) if preg else "",
                person.last_reading_at.isoformat() if person.last_reading_at else "",
            ]
        )
    return rows
