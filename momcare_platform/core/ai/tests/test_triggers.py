"""The two signal-based triggers: patient creation and a new reading.
No manual regenerate endpoint exists -- these, plus the periodic command
(Task 9) and the deactivation call (Task 10), are the only paths in."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.apps import apps as django_apps
from django.utils import timezone

from momcare_platform.core.ai.models import AISummary
from momcare_platform.core.patients.services import onboard_patient

pytestmark = pytest.mark.django_db

# Resolved via the app registry, not a static import: both live in
# modules.pregnancy.vitals, which core (this test included) must never
# import statically -- the `core must not import modules` contract.
RiskAssessment = django_apps.get_model("monitoring", "RiskAssessment")
VitalReading = django_apps.get_model("monitoring", "VitalReading")

HIGH_VITALS = {
    "systolic_bp": 185,
    "diastolic_bp": 125,
    "heart_rate": 130,
    "body_temp_f": 103.0,
    "hemoglobin": 6.0,
    "blood_glucose": 250,
    "stress_score": 9,
    "phys_activity_score": 1,
}
LOW_VITALS = {
    "systolic_bp": 110,
    "diastolic_bp": 70,
    "heart_rate": 75,
    "body_temp_f": 98.6,
    "hemoglobin": 12.0,
    "blood_glucose": 90,
    "stress_score": 2,
    "phys_activity_score": 7,
}


def test_creating_a_patient_generates_the_first_summary(make_hospital):
    hospital = make_hospital("Enrollment Trigger Hospital")

    with patch(
        "momcare_platform.core.ai.openrouter_client.generate",
        return_value="Newly enrolled, no data yet.",
    ) as mock_generate:
        patient = onboard_patient(
            organization=hospital.org,
            patient_data={"first_name": "Hina", "last_name": "Yousaf"},
        )

    assert mock_generate.called
    assert AISummary.objects.get(patient=patient).content == "Newly enrolled, no data yet."


def test_enrollment_summary_includes_pregnancy_data_when_provided_at_onboarding(make_hospital):
    """Important review finding: the enrollment trigger used to fire from a
    Patient post_save signal, which runs before onboard_patient() creates
    the pregnancy -- so a patient onboarded WITH obstetric data always got a
    first summary describing her as having no pregnancy at all."""
    hospital = make_hospital("Enrollment With Pregnancy Hospital")

    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value="ok") as mock_generate:
        onboard_patient(
            organization=hospital.org,
            patient_data={"first_name": "Farah", "last_name": "Baig"},
            pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=28)},
        )

    assert mock_generate.called
    sent_prompt = mock_generate.call_args.args[0]
    assert "gestational_age" in sent_prompt
    assert "not on file" not in sent_prompt.split("gestational_age")[1].split("\n")[0]


def test_a_risk_level_change_triggers_a_regeneration(make_hospital):
    hospital = make_hospital("Risk Change Trigger Hospital")
    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value="Enrollment summary."):
        patient = onboard_patient(
            organization=hospital.org,
            patient_data={"first_name": "Rabia", "last_name": "Anwar"},
            pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=28)},
        )
    pregnancy = patient.current_pregnancy
    AISummary.objects.filter(patient=patient).update(risk_level_at_generation=RiskAssessment.LEVEL_LOW)

    with patch(
        "momcare_platform.core.ai.openrouter_client.generate",
        return_value="Risk just went High.",
    ) as mock_generate:
        VitalReading.objects.create(
            pregnancy=pregnancy,
            recorded_at=timezone.now(),
            source=VitalReading.SOURCE_MANUAL,
            **HIGH_VITALS,
        )

    assert mock_generate.called
    assert AISummary.objects.get(patient=patient).content == "Risk just went High."


def _onboard_with_summary(hospital, first_name, *, risk_level, generated_hours_ago=0):
    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value="Enrollment summary."):
        patient = onboard_patient(
            organization=hospital.org,
            patient_data={"first_name": first_name, "last_name": "Chaudhry"},
            pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=20)},
        )
    AISummary.objects.filter(patient=patient).update(
        risk_level_at_generation=risk_level,
        generated_at=timezone.now() - timedelta(hours=generated_hours_ago),
    )
    return patient


def _low_reading(pregnancy):
    return VitalReading.objects.create(
        pregnancy=pregnancy,
        recorded_at=timezone.now(),
        source=VitalReading.SOURCE_MANUAL,
        **LOW_VITALS,
    )


def test_a_reading_at_the_same_risk_level_does_not_regenerate_a_fresh_summary(make_hospital):
    """Phase 2 debounce: re-narrowed from "every reading" (one paid AI call per
    reading inside the request). Same final level + a summary under a day old =
    no call; the 4-hourly refresh sweep still keeps it current."""
    patient = _onboard_with_summary(make_hospital("Risk Unchanged Hospital"), "Nida", risk_level="low")

    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value="Should not run.") as mock_generate:
        _low_reading(patient.current_pregnancy)

    assert not mock_generate.called
    assert AISummary.objects.get(patient=patient).content == "Enrollment summary."


def test_a_reading_at_the_same_level_regenerates_a_summary_older_than_a_day(make_hospital):
    patient = _onboard_with_summary(
        make_hospital("Risk Unchanged Stale Hospital"), "Sana", risk_level="low", generated_hours_ago=25
    )

    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value="Daily refresh.") as mock_generate:
        _low_reading(patient.current_pregnancy)

    assert mock_generate.called
    assert AISummary.objects.get(patient=patient).content == "Daily refresh."


def test_reviewing_an_assessment_does_not_regenerate_the_summary(make_hospital):
    """Signals fire on create only: a review saves the same RiskAssessment row
    again (review_status, confirmed level) and used to re-run the AI each time."""
    patient = _onboard_with_summary(make_hospital("Review Save Hospital"), "Amna", risk_level="high")
    reading = _low_reading(patient.current_pregnancy)  # low != high: regenerates once
    assessment = RiskAssessment.objects.get(reading=reading)
    AISummary.objects.filter(patient=patient).update(risk_level_at_generation="", content="Before review.")

    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value="Should not run.") as mock_generate:
        assessment.review_status = RiskAssessment.REVIEW_REVIEWED
        assessment.confirmed_risk_level = RiskAssessment.LEVEL_LOW
        assessment.save()

    assert not mock_generate.called
    assert AISummary.objects.get(patient=patient).content == "Before review."


def test_a_verified_lab_report_refreshes_a_fresh_summary_at_the_same_level(make_hospital):
    """The debounce is for the band's five-minute windows. A verified report is rare and
    brings her newest Hb/glucose: left debounced, the summary kept calling the older value
    "her latest" (seen live 10 Dec 2026: glucose 118 shown after a verified 92)."""
    patient = _onboard_with_summary(make_hospital("Report Refresh Hospital"), "Hina", risk_level="low")

    with patch(
        "momcare_platform.core.ai.openrouter_client.generate", return_value="After the report."
    ) as mock_generate:
        VitalReading.objects.create(
            pregnancy=patient.current_pregnancy,
            recorded_at=timezone.now(),
            source=VitalReading.SOURCE_LAB_REPORT,
            **LOW_VITALS,
        )

    assert mock_generate.called
    assert AISummary.objects.get(patient=patient).content == "After the report."
