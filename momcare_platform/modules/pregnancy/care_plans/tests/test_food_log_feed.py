"""Phase 14: the weekly nutrition plan hears what her food log shows -- counts and
averages of the last 7 complete days, never a food name, a note or her name."""

from __future__ import annotations

from datetime import timedelta

import pytest

from momcare_platform.modules.pregnancy.care_plans.tests.conftest import MEDIUM, current_plan
from momcare_platform.modules.pregnancy.nutrition.models import MealEntry
from momcare_platform.modules.pregnancy.shared import local_today

pytestmark = pytest.mark.django_db


def _log(patient, user, day, name, **nutrients):
    return MealEntry.objects.create(
        organization=patient.organization,
        patient=patient,
        pregnancy=patient.current_pregnancy,
        log_date=day,
        meal_slot="lunch",
        source="search",
        provider="local",
        food_name=name,
        note="ate with my sister",
        logged_by=user,
        **nutrients,
    )


def test_the_nutrition_prompt_carries_the_food_log_summary_and_nothing_identifying(
    make_hospital, make_patient, add_reading, patient_user, fake_model
):
    patient = make_patient(make_hospital("Food Log Hospital"), first_name="Zarmeena", weeks=20)
    user = patient_user(patient).user
    yesterday = local_today(patient.current_pregnancy) - timedelta(days=1)
    _log(
        patient,
        user,
        yesterday,
        "Secret Biryani",
        protein_g=20,
        iron_mg=3,
        calcium_mg=100,
        fibre_g=5,
        carbohydrate_g=90,
    )
    _log(patient, user, yesterday - timedelta(days=3), "Mystery Halwa")  # typed-like: no nutrient data
    # Outside the 7-day window: not counted.
    _log(patient, user, yesterday - timedelta(days=9), "Old Kheer", protein_g=80)

    add_reading(patient, MEDIUM)

    nutrition = fake_model.calls_for("nutrition")[0]
    exercise = fake_model.calls_for("exercise")[0]
    assert "WHAT HER FOOD LOG SHOWS" in nutrition
    assert "Days with food logged: 2 of 7." in nutrition
    # Review batch 50: the typed-only day has no score, so it is never "off target".
    assert "iron: off target on 1 of 2 logged days." in nutrition
    assert "1 logged food(s) had no nutrient data" in nutrition
    for secret in ("Secret Biryani", "Mystery Halwa", "Old Kheer", "sister", "Zarmeena"):
        assert secret not in nutrition
    assert "FOOD LOG" not in exercise  # food is the nutrition plan's business only

    version = current_plan(patient).versions.get(section="nutrition")
    assert version.inputs["food_log"]["days_logged"] == 2


def test_no_food_logged_is_said_as_no_information(make_hospital, make_patient, add_reading, fake_model):
    patient = make_patient(make_hospital("Empty Log Hospital"), weeks=20)
    add_reading(patient, MEDIUM)
    nutrition = fake_model.calls_for("nutrition")[0]
    assert "She logged no food in the last 7 days (no information" in nutrition
