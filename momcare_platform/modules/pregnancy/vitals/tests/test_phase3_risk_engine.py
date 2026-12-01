"""Risk engine v2 (Phase 3): model plus guideline safety net.

Real trained model, real Postgres, nothing mocked. The model-only cases use
vitals probed against the trained artifact (see each constant's comment), so
the expected model level is a fact about it, not a guess.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from momcare_platform.core.patients.models import Patient
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.modules.pregnancy.vitals import bounds as bound_services
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment, VitalReading
from momcare_platform.modules.pregnancy.vitals.services import current_risk, reassess_risk

pytestmark = pytest.mark.django_db

# Model Low (the same row test_reassess_risk.py proves), and inside every
# safety-net normal range.
LOW_VITALS = {
    "systolic_bp": 118,
    "diastolic_bp": 76,
    "body_temp_f": 98.2,
    "heart_rate": 82,
    "hemoglobin": 12.1,
    "blood_glucose": 92,
    "glucose_context": "random",
    "stress_score": 3,
    "phys_activity_score": 6,
}
# Probed 1 Dec 2026 against artifact v1: the model says High (~0.85) at age 40,
# while every value sits inside the safety net's normal ranges (glucose 130 is
# random, < 140).
MODEL_HIGH_NET_LOW = {
    "systolic_bp": 138,
    "diastolic_bp": 70,
    "heart_rate": 90,
    "body_temp_f": 98.0,
    "hemoglobin": 13,
    "blood_glucose": 130,
    "glucose_context": "random",
    "stress_score": 6,
    "phys_activity_score": 8,
}


def dob_for(age: int) -> date:
    return date.today() - timedelta(days=365 * age + 60)


@pytest.fixture
def pregnancy_for(db):
    def _make(hospital, *, age=28, weeks=30):
        patient = onboard_patient(
            organization=hospital.org,
            patient_data={"first_name": "Ayesha", "last_name": "Bibi", "date_of_birth": dob_for(age)},
            pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=weeks)},
        )
        return patient.current_pregnancy

    return _make


def add(pregnancy, *, minutes_ago=10, **values):
    reading = VitalReading.objects.create(
        pregnancy=pregnancy,
        recorded_at=timezone.now() - timedelta(minutes=minutes_ago),
        source=VitalReading.SOURCE_MANUAL,
        **values,
    )
    return reading, reading.risk_assessments.latest("assessed_at")


# ── Fusion ───────────────────────────────────────────────────────────────────


def test_model_low_and_net_high_is_high(make_hospital, pregnancy_for):
    """SpO2 is not a model input, so the model stays Low; the net's <95 line
    makes the reading High, and the net is named as the source."""
    pregnancy = pregnancy_for(make_hospital("Fusion A"))
    _, assessment = add(pregnancy, **LOW_VITALS, spo2=92)

    assert assessment.model_level == RiskAssessment.LEVEL_LOW
    assert assessment.safety_net_level == RiskAssessment.LEVEL_HIGH
    assert assessment.final_risk_level == RiskAssessment.LEVEL_HIGH
    assert assessment.final_source == RiskAssessment.SOURCE_SAFETY_NET
    reason = assessment.safety_net_reasons[0]
    assert (reason["metric"], reason["value"], reason["band"]) == ("spo2", 92.0, "severe_low")
    assert "MEOWS" in reason["source"]


def test_model_high_and_net_low_is_high(make_hospital, pregnancy_for):
    pregnancy = pregnancy_for(make_hospital("Fusion B"), age=40)
    _, assessment = add(pregnancy, **MODEL_HIGH_NET_LOW)

    assert assessment.safety_net_level == RiskAssessment.LEVEL_LOW
    assert assessment.model_level == RiskAssessment.LEVEL_HIGH
    assert assessment.final_risk_level == RiskAssessment.LEVEL_HIGH
    assert assessment.final_source == RiskAssessment.SOURCE_MODEL
    assert assessment.safety_net_reasons == []


def test_both_low_is_low_from_both(make_hospital, pregnancy_for):
    pregnancy = pregnancy_for(make_hospital("Fusion C"))
    _, assessment = add(pregnancy, **LOW_VITALS)

    assert assessment.final_risk_level == RiskAssessment.LEVEL_LOW
    assert assessment.final_source == RiskAssessment.SOURCE_BOTH


def test_the_confidence_gate_never_changes_the_final_level(make_hospital, pregnancy_for):
    hospital = make_hospital("Gate Hospital")
    hospital.org.confidence_threshold = Decimal("0.999")
    hospital.org.save(update_fields=["confidence_threshold"])
    pregnancy = pregnancy_for(hospital)
    _, assessment = add(pregnancy, **LOW_VITALS)

    assert assessment.flagged_for_review is True
    assert assessment.final_risk_level == RiskAssessment.LEVEL_LOW


def test_net_alone_scores_when_the_model_cannot(make_hospital, pregnancy_for):
    """No date of birth, no other model input: predict() refuses, the net still
    judges the SpO2 it was given, and the model side stays blank."""
    hospital = make_hospital("Net Alone Hospital")
    patient = onboard_patient(
        organization=hospital.org,
        patient_data={"first_name": "Zara", "last_name": "Khan"},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=20)},
    )
    _, assessment = add(patient.current_pregnancy, spo2=93)

    assert assessment.risk_level == ""
    assert assessment.model_level == ""
    assert assessment.confidence is None
    assert assessment.final_risk_level == RiskAssessment.LEVEL_HIGH
    assert assessment.final_source == RiskAssessment.SOURCE_SAFETY_NET
    assert assessment.inputs_used["age"] == {"value": None, "source": "missing"}


# ── Completeness: a missing value never makes a reading look Low ─────────────


def test_missing_metrics_are_recorded_not_guessed(make_hospital, pregnancy_for):
    pregnancy = pregnancy_for(make_hospital("Partial Hospital"))
    _, assessment = add(pregnancy, systolic_bp=120, diastolic_bp=80)

    assert assessment.completeness == "partial"
    assert "spo2" in assessment.missing_metrics
    assert "hemoglobin" in assessment.missing_metrics
    assert set(assessment.safety_net_metrics) == {"systolic_bp", "diastolic_bp"}


# ── Age from date of birth ───────────────────────────────────────────────────


def test_age_comes_from_the_date_of_birth_not_the_reading(make_hospital, pregnancy_for):
    pregnancy = pregnancy_for(make_hospital("Age Hospital"), age=33)
    _, assessment = add(pregnancy, **LOW_VITALS, age=19)

    assert assessment.inputs_used["age"] == {"value": 33, "source": "date_of_birth"}


def test_the_readings_age_is_used_only_without_a_date_of_birth(make_hospital):
    hospital = make_hospital("Fallback Age Hospital")
    patient = onboard_patient(
        organization=hospital.org,
        patient_data={"first_name": "Zara", "last_name": "Khan"},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=20)},
    )
    _, assessment = add(patient.current_pregnancy, **LOW_VITALS, age=27)

    assert assessment.inputs_used["age"] == {"value": 27, "source": "reading"}


# ── The reading just saved, not the latest ───────────────────────────────────


def test_an_out_of_order_reading_gets_its_own_row(make_hospital, pregnancy_for):
    """A backdated reading used to be skipped: scoring always looked at the
    newest reading, so the late one was never scored and the newest was
    scored twice."""
    pregnancy = pregnancy_for(make_hospital("Order Hospital"))
    newer, newer_assessment = add(pregnancy, minutes_ago=10, **LOW_VITALS)
    older, older_assessment = add(pregnancy, minutes_ago=120, **{**LOW_VITALS, "spo2": 91})

    assert older_assessment.reading == older
    assert newer_assessment.reading == newer
    assert older_assessment.final_risk_level == RiskAssessment.LEVEL_HIGH
    # The standing level is still the newest reading's, in clinical time.
    assert current_risk(pregnancy) == newer_assessment
    assert pregnancy.risk_assessments.count() == 2


# ── Carry-forward ────────────────────────────────────────────────────────────


def test_hemoglobin_is_carried_forward_until_the_next_test(make_hospital, pregnancy_for):
    pregnancy = pregnancy_for(make_hospital("Carry Hb Hospital"))
    lab, _ = add(pregnancy, minutes_ago=60 * 24 * 40, hemoglobin=9.0)  # 40 days ago
    _, assessment = add(pregnancy, systolic_bp=118, diastolic_bp=76)

    used = assessment.inputs_used["hemoglobin"]
    assert used["carried_forward"] is True
    assert used["value"] == 9.0
    assert used["reading_id"] == str(lab.pk)
    assert assessment.safety_net_metrics["hemoglobin"]["level"] == RiskAssessment.LEVEL_MEDIUM
    reason = next(r for r in assessment.safety_net_reasons if r["metric"] == "hemoglobin")
    assert reason["carried_forward"] is True

    # A newer test replaces it.
    add(pregnancy, minutes_ago=5, hemoglobin=12.0)
    _, later = add(pregnancy, minutes_ago=1, systolic_bp=118, diastolic_bp=76)
    assert later.inputs_used["hemoglobin"]["value"] == 12.0


def test_glucose_is_carried_for_seven_days_only(make_hospital, pregnancy_for):
    pregnancy = pregnancy_for(make_hospital("Carry Glucose Hospital"))
    add(pregnancy, minutes_ago=60 * 24 * 8, blood_glucose=150, glucose_context="fasting")
    _, stale = add(pregnancy, systolic_bp=118, diastolic_bp=76)
    assert "blood_glucose" not in stale.inputs_used
    assert "blood_glucose" in stale.missing_metrics

    add(pregnancy, minutes_ago=60 * 24 * 6, blood_glucose=150, glucose_context="fasting")
    _, fresh = add(pregnancy, minutes_ago=5, systolic_bp=118, diastolic_bp=76)
    assert fresh.inputs_used["blood_glucose"]["value"] == 150.0
    # Its own context travels with it: fasting 150 is High (>= 126).
    assert fresh.safety_net_metrics["glucose_fasting"]["level"] == RiskAssessment.LEVEL_HIGH


def test_a_low_glucose_is_never_carried_past_24_hours(make_hospital, pregnancy_for):
    pregnancy = pregnancy_for(make_hospital("Hypo Hospital"))
    add(pregnancy, minutes_ago=60 * 25, blood_glucose=60, glucose_context="random")
    _, later = add(pregnancy, systolic_bp=118, diastolic_bp=76)
    assert "blood_glucose" not in later.inputs_used

    add(pregnancy, minutes_ago=60 * 5, blood_glucose=60, glucose_context="random")
    _, within = add(pregnancy, minutes_ago=1, systolic_bp=118, diastolic_bp=76)
    assert within.inputs_used["blood_glucose"]["value"] == 60.0


# ── Bounds feed the net, and are snapshotted ────────────────────────────────


def test_a_patient_bound_changes_the_level_and_is_snapshotted(make_hospital, pregnancy_for):
    hospital = make_hospital("Bound Hospital")
    pregnancy = pregnancy_for(hospital)
    _, before = add(pregnancy, minutes_ago=20, systolic_bp=145, diastolic_bp=80)
    assert before.safety_net_level == RiskAssessment.LEVEL_MEDIUM

    bound_services.update_bounds(
        organization=hospital.org,
        patient=pregnancy.patient,
        items=[{"metric": "systolic_bp", "normal_min": Decimal("95"), "normal_max": Decimal("150")}],
        reason="Known chronic hypertension, well controlled",
        actor=hospital.admin,
    )
    _, after = add(pregnancy, minutes_ago=10, systolic_bp=145, diastolic_bp=80)

    assert after.safety_net_level == RiskAssessment.LEVEL_LOW
    assert after.bounds_snapshot["systolic_bp"] == {"normal_min": 95.0, "normal_max": 150.0, "source_level": "patient"}
    # The older row keeps the bounds it was judged by.
    before.refresh_from_db()
    assert before.bounds_snapshot["systolic_bp"]["source_level"] == "platform"


def test_hemoglobin_uses_the_trimester_rule(make_hospital, pregnancy_for):
    hospital = make_hospital("Trimester Hospital")
    second = pregnancy_for(hospital, weeks=20)
    _, t2 = add(second, hemoglobin=10.6)
    assert t2.safety_net_metrics["hemoglobin"]["level"] == RiskAssessment.LEVEL_LOW

    hospital_b = make_hospital("Trimester Hospital B")
    third = pregnancy_for(hospital_b, weeks=30)
    _, t3 = add(third, hemoglobin=10.6)
    assert t3.safety_net_metrics["hemoglobin"]["level"] == RiskAssessment.LEVEL_MEDIUM


# ── Level changes (D17) ──────────────────────────────────────────────────────


def test_only_level_changes_are_marked_and_feed_unseen_readings(make_hospital, pregnancy_for):
    pregnancy = pregnancy_for(make_hospital("Change Hospital"))
    _, first = add(pregnancy, minutes_ago=30, **LOW_VITALS)
    _, same = add(pregnancy, minutes_ago=20, **LOW_VITALS)
    reading, worse = add(pregnancy, minutes_ago=10, **{**LOW_VITALS, "spo2": 92})

    assert first.level_changed is True  # from nothing
    assert same.level_changed is False
    assert worse.level_changed is True
    assert worse.previous_risk_level == RiskAssessment.LEVEL_LOW
    patient = Patient.objects.get(pk=pregnancy.patient_id)
    assert patient.last_risk_change_at == reading.recorded_at


def test_rescoring_the_same_reading_is_not_a_new_change(make_hospital, pregnancy_for):
    pregnancy = pregnancy_for(make_hospital("Rescore Hospital"))
    add(pregnancy, **LOW_VITALS)
    again = reassess_risk(pregnancy)
    assert again is not None
    assert again.level_changed is False
