"""Labels shown are worked out from the reading by today's rules, never read
from the row: until 21 Dec 2026 a glucose of 30 was stored as "Normal"."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.utils import timezone

from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment, VitalReading

OLD_LABELS = {
    "bp_category": "Normal",
    "heart_rate_category": "Normal",
    "temperature_category": "Normal",
    "glucose_category": "Normal",
    "hemoglobin_category": "Normal",
}


def _read(pregnancy, *, days_ago=1, **values):
    reading = VitalReading.objects.create(
        pregnancy=pregnancy,
        recorded_at=timezone.now() - timedelta(days=days_ago),
        source=VitalReading.SOURCE_MANUAL,
        systolic_bp=118,
        diastolic_bp=76,
        heart_rate=82,
        **values,
    )
    return reading.risk_assessments.get()


@pytest.fixture
def old_low_glucose(clinic):
    """A glucose of 30 whose row still carries the old wording."""
    assessment = _read(clinic.pregnancy, blood_glucose="30", glucose_context="random")
    RiskAssessment.objects.filter(pk=assessment.pk).update(**OLD_LABELS)
    return SimpleNamespace(clinic=clinic, pk=assessment.pk)


def test_her_home_and_risk_never_call_a_glucose_of_30_normal(client, old_low_glucose):
    clinic = old_low_glucose.clinic
    home = client.get("/api/my-home/", **clinic.mother_auth).json()
    assert float(home["latest_vitals"]["reading"]["blood_glucose"]) == 30
    assert home["latest_vitals"]["status_labels"]["blood_glucose"] == "Low"

    risk = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/my-risk/", **clinic.mother_auth).json()
    assert risk["current"]["glucose_category"] == "Low"
    assert risk["current"]["bp_category"] == "Normal"
    # The record of the scoring day is not rewritten.
    assert RiskAssessment.objects.get(pk=old_low_glucose.pk).glucose_category == "Normal"


def test_staff_and_the_alert_reason_use_the_current_label(old_low_glucose):
    from momcare_platform.modules.pregnancy.vitals.api.serializers import RiskAssessmentSerializer  # noqa: PLC0415

    RiskAssessment.objects.filter(pk=old_low_glucose.pk).update(safety_net_reasons=[])
    assessment = RiskAssessment.objects.get(pk=old_low_glucose.pk)
    assert RiskAssessmentSerializer(assessment).data["glucose_category"] == "Low"
    alert = Alert.objects.get(pregnancy=old_low_glucose.clinic.pregnancy, source=Alert.SOURCE_VITALS)
    assert alert.assessment_id == assessment.pk
    assert alert.reasons == ["Glucose: Low"]


@pytest.mark.parametrize("values", [{"hemoglobin": "10.7"}, {"hemoglobin": "6.5"}, {"body_temp_f": "100.4"}])
def test_a_new_reading_shows_exactly_what_it_stores(clinic, values):
    assessment = _read(clinic.pregnancy, **values)
    stored = {field: getattr(assessment, field) for field in RiskAssessment.CATEGORY_FIELDS}
    assert assessment.current_categories() == stored


def test_a_carried_forward_value_keeps_its_label_and_its_timing(clinic):
    _read(clinic.pregnancy, days_ago=2, hemoglobin="6.5", blood_glucose="95", glucose_context="fasting")
    later = _read(clinic.pregnancy, days_ago=1)
    assert later.reading.blood_glucose is None
    current = later.current_categories()
    assert (current["glucose_category"], current["hemoglobin_category"]) == ("High", "Severe Anemia")
    assert current["glucose_category"] == later.glucose_category


def test_a_vital_that_was_not_measured_has_no_label(clinic):
    assessment = _read(clinic.pregnancy)
    RiskAssessment.objects.filter(pk=assessment.pk).update(**OLD_LABELS)
    assessment.refresh_from_db()
    current = assessment.current_categories()
    assert (current["glucose_category"], current["temperature_category"]) == ("", "")
