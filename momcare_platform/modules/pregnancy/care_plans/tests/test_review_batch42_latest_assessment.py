"""Review batch 42: the care plan builds from her newest reading in clinical time.

Failed before the fix: `_latest_assessment` took the newest SCORE, so a late,
backdated reading (a report collected weeks ago, verified today) became the
reading a replan was built from.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.ai.tests.test_data_snapshot import patient_with_data  # noqa: F401
from momcare_platform.modules.pregnancy.care_plans.services import _latest_assessment
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

pytestmark = pytest.mark.django_db


def test_a_backdated_reading_is_not_the_latest(patient_with_data):  # noqa: F811
    pregnancy = patient_with_data.current_pregnancy
    today = _latest_assessment(pregnancy)
    assert today is not None
    VitalReading.objects.create(
        pregnancy=pregnancy,
        recorded_at=timezone.now() - timedelta(days=21),
        source=VitalReading.SOURCE_MANUAL,
        systolic_bp=112,
        diastolic_bp=72,
        heart_rate=80,
    )
    assert _latest_assessment(pregnancy).reading_id == today.reading_id
