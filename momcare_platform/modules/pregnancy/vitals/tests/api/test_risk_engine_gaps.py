"""The gaps found on 21 Dec 2026, end to end through the API with the real model.

A teammate entered a high haemoglobin and the system answered as if it were
normal. The full audit found the same kind of gap in several places; each test
here is one of them, through the same endpoints the portal and the app use.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.vitals.models import DataBound, RiskAssessment

pytestmark = pytest.mark.django_db

ORDINARY = {
    "systolic_bp": 115,
    "diastolic_bp": 75,
    "heart_rate": 82,
    "body_temp_f": 98.4,
    "blood_glucose": 85,
    "glucose_context": "fasting",
    "stress_score": 3,
    "phys_activity_score": 5,
    "spo2": 98,
    "respiratory_rate": 16,
    "hemoglobin": 12,
    "source": "manual",
}


@pytest.fixture
def world(make_hospital, auth):
    def _make(weeks=30):
        hospital = make_hospital(f"Gaps {weeks}")
        patient = onboard_patient(
            organization=hospital.org,
            patient_data={"first_name": "Ayesha", "last_name": "Bibi", "date_of_birth": date(1996, 4, 12)},
            pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=weeks)},
        )
        return hospital, patient, patient.current_pregnancy, auth(hospital.admin.email)

    return _make


def record(client, pregnancy, headers, **values):
    body = {**ORDINARY, **values}
    body = {k: v for k, v in body.items() if v is not None}
    response = client.post(
        f"/api/pregnancies/{pregnancy.id}/readings/",
        data=json.dumps(body),
        content_type="application/json",
        **headers,
    )
    assert response.status_code == 201, response.content
    return RiskAssessment.objects.filter(reading_id=response.json()["id"]).first()


# ── High haemoglobin ───────────────────────────────────────────────────────


@pytest.mark.parametrize("hb", [17, 20, 25])
def test_a_high_hemoglobin_is_medium_risk_with_a_high_label_and_an_alert(client, world, hb):
    _, _, pregnancy, admin = world()
    assessment = record(client, pregnancy, admin, hemoglobin=hb)

    assert assessment.final_risk_level == RiskAssessment.LEVEL_MEDIUM
    assert assessment.hemoglobin_category == "High"
    reason = next(r for r in assessment.safety_net_reasons if r["metric"] == "hemoglobin")
    assert (reason["band"], reason["level"]) == ("above_normal", "medium")
    assert "WHO-PV16" in reason["source_keys"]
    assert Alert.objects.filter(pregnancy=pregnancy, status=Alert.STATUS_OPEN).exists()


def test_a_value_the_model_never_saw_is_sent_for_review(client, world):
    _, _, pregnancy, admin = world()
    inside = record(client, pregnancy, admin, hemoglobin=17)  # trained up to 19.0
    outside = record(client, pregnancy, admin, hemoglobin=20)

    assert inside.inputs_used["model_out_of_range"] == []
    assert outside.inputs_used["model_out_of_range"] == ["hemoglobin"]
    assert outside.flagged_for_review is True


def test_the_patient_is_told_her_hemoglobin_is_high(client, world):
    from momcare_platform.modules.pregnancy.vitals.api.serializers import plain_reason  # noqa: PLC0415

    _, _, pregnancy, admin = world()
    assessment = record(client, pregnancy, admin, hemoglobin=20)
    assert plain_reason(assessment) == "Your hemoglobin (blood count) is high."


# ── Low diastolic ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("diastolic", "level", "label"), [(56, "medium", "Low"), (40, "medium", "Low"), (57, "low", "Normal")]
)
def test_a_low_diastolic_is_medium_with_a_low_label(client, world, diastolic, level, label):
    _, _, pregnancy, admin = world()
    assessment = record(client, pregnancy, admin, diastolic_bp=diastolic)
    assert (assessment.final_risk_level, assessment.bp_category) == (level, label)


# ── Labels never contradict the risk ────────────────────────────────────────


def test_glucose_labels_follow_the_sample_timing(client, world):
    _, _, pregnancy, admin = world()
    low = record(client, pregnancy, admin, blood_glucose=40, glucose_context="random")
    after_meal = record(client, pregnancy, admin, blood_glucose=130, glucose_context="post_meal_1h")
    fasting = record(client, pregnancy, admin, blood_glucose=95, glucose_context="fasting")

    assert (low.glucose_category, low.final_risk_level) == ("Low", "high")
    assert (after_meal.glucose_category, after_meal.final_risk_level) == ("Normal", "low")
    assert (fasting.glucose_category, fasting.final_risk_level) == ("High", "medium")


def test_a_second_trimester_hemoglobin_of_10_7_is_not_called_anaemia(client, world):
    _, _, pregnancy, admin = world(weeks=20)
    assessment = record(client, pregnancy, admin, hemoglobin=10.7)
    assert (assessment.hemoglobin_category, assessment.final_risk_level) == ("Normal", "low")


def test_a_temperature_of_100_4_is_the_fever_line(client, world):
    _, _, pregnancy, admin = world()
    assessment = record(client, pregnancy, admin, body_temp_f=100.4)
    assert (assessment.temperature_category, assessment.final_risk_level) == ("Fever", "high")


# ── The model never answers from her age alone ──────────────────────────────


def test_an_spo2_only_reading_is_scored_by_the_safety_net_alone(client, world):
    _, _, pregnancy, admin = world()
    only_spo2 = {k: None for k in ORDINARY if k not in ("source", "spo2")}
    assessment = record(client, pregnancy, admin, **only_spo2)
    # Carried haemoglobin and glucose from the onboarding labs would give the
    # model something real; this pregnancy has none, so the model stays silent.
    assert assessment.risk_level == ""
    assert assessment.confidence is None
    assert (assessment.final_risk_level, assessment.final_source) == ("low", RiskAssessment.SOURCE_SAFETY_NET)


def test_a_stress_score_alone_is_not_assessed(client, world):
    _, _, pregnancy, admin = world()
    only_stress = {k: None for k in ORDINARY if k not in ("source", "stress_score")}
    assert record(client, pregnancy, admin, **only_stress) is None


# ── Custom ranges saved before the new lines ────────────────────────────────


def test_a_hospital_range_saved_before_the_high_line_does_not_silence_it(client, world):
    hospital, patient, pregnancy, admin = world()
    # As saved before 21 Dec 2026: only the low side was checked, max NULL.
    DataBound.objects.create(organization=hospital.org, metric="hemoglobin", normal_min=10, normal_max=None)

    hb = next(
        row
        for row in client.get(f"/api/data-bounds/?patient={patient.id}", **admin).json()["results"]
        if row["metric"] == "hemoglobin"
    )
    assert (hb["normal_min"], hb["normal_max"], hb["is_custom"]) == (10.0, 16.0, True)

    assessment = record(client, pregnancy, admin, hemoglobin=20)
    assert assessment.final_risk_level == RiskAssessment.LEVEL_MEDIUM
    assert record(client, pregnancy, admin, hemoglobin=10.5).safety_net_level == "low"


# ── Statistics recount the labels the same way ──────────────────────────────


def test_statistics_use_the_new_bands(client, world):
    _, _, pregnancy, admin = world()
    record(client, pregnancy, admin, hemoglobin=20, blood_glucose=40, glucose_context="random")
    url = f"/api/pregnancies/{pregnancy.id}/readings/?period=1_week&reading_type="
    hb = client.get(url + "hemoglobin", **admin).json()["statistics"]["categories"]["hemoglobin_category"]
    glucose = client.get(url + "blood_glucose", **admin).json()["statistics"]["categories"]["glucose_category"]

    assert [b["key"] for b in hb["bands"]] == ["Severe Anemia", "Moderate Anemia", "Mild Anemia", "Normal", "High"]
    assert {b["key"]: b["count"] for b in hb["bands"]}["High"] == 1
    assert [b["key"] for b in glucose["bands"]] == ["Low", "Normal", "High"]
    assert {b["key"]: b["count"] for b in glucose["bands"]}["Low"] == 1


def test_the_refusal_says_it_is_not_the_normal_range(client, world):
    _, _, pregnancy, admin = world()
    response = client.post(
        f"/api/pregnancies/{pregnancy.id}/readings/",
        data=json.dumps({**ORDINARY, "hemoglobin": 30}),
        content_type="application/json",
        **admin,
    )
    assert response.status_code == 400
    assert response.json()["hemoglobin"] == [
        "Hemoglobin must be between 2 and 25 g/dL to be recorded. Please correct it."
    ]
