"""Review batch 42: the AI snapshot's "current" values are her latest in clinical time.

Failed before the fix: `current_risk_level` came from the newest SCORE, so a
backdated reading (a lab report collected weeks ago, verified today) became her
risk today; and an empty band window (band off) was quoted as her latest
reading, every value None.
"""

from datetime import timedelta

import pytest
from django.apps import apps as django_apps
from django.utils import timezone

from momcare_platform.core.ai.services import _build_data_snapshot
from momcare_platform.core.ai.tests.test_data_snapshot import patient_with_data  # noqa: F401

pytestmark = pytest.mark.django_db
VitalReading = django_apps.get_model("monitoring", "VitalReading")

LOW = {"systolic_bp": 112, "diastolic_bp": 72, "heart_rate": 80, "body_temp_f": 98.4, "hemoglobin": 12.5}


def test_a_backdated_reading_is_not_her_current_risk(patient_with_data):  # noqa: F811
    patient = patient_with_data
    before = _build_data_snapshot(patient)["current_risk_level"]
    VitalReading.objects.create(
        pregnancy=patient.current_pregnancy,
        recorded_at=timezone.now() - timedelta(days=21),
        source=VitalReading.SOURCE_MANUAL,
        **LOW,
    )
    assert _build_data_snapshot(patient)["current_risk_level"] == before


def test_an_empty_band_window_is_not_her_latest_reading(patient_with_data):  # noqa: F811
    patient = patient_with_data
    now = timezone.now()
    VitalReading.objects.create(
        pregnancy=patient.current_pregnancy,
        recorded_at=now + timedelta(seconds=5),
        source=VitalReading.SOURCE_DEVICE,
        window_start=now - timedelta(minutes=5),
        window_end=now + timedelta(seconds=5),
        window_quality=VitalReading.QUALITY_EMPTY,
    )
    assert _build_data_snapshot(patient)["latest_readings"]["systolic_bp"] == 185
