"""Review batch 41: an empty band window is never her latest reading."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.modules.pregnancy.vitals.models import VitalReading
from momcare_platform.modules.pregnancy.vitals.services import latest_readings

pytestmark = pytest.mark.django_db


def test_an_empty_window_does_not_replace_her_real_latest_reading(clinic):
    now = timezone.now()
    real = VitalReading.objects.create(
        pregnancy=clinic.pregnancy,
        recorded_at=now - timedelta(minutes=10),
        source=VitalReading.SOURCE_MANUAL,
        systolic_bp=118,
        diastolic_bp=76,
        heart_rate=82,
    )
    VitalReading.objects.create(
        pregnancy=clinic.pregnancy,
        recorded_at=now - timedelta(minutes=1),
        source=VitalReading.SOURCE_DEVICE,
        window_start=now - timedelta(minutes=6),
        window_end=now - timedelta(minutes=1),
        window_quality=VitalReading.QUALITY_EMPTY,
    )

    assert latest_readings(clinic.pregnancy) == real
