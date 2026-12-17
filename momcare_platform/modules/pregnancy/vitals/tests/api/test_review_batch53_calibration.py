"""Review batch 53: the calibration report counts at most three pairs a woman
(85 women x 3 = ISO 81060-2's 255) and keeps one pair per window PER VITAL."""

from __future__ import annotations

import random
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.modules.pregnancy.vitals import calibration
from momcare_platform.modules.pregnancy.vitals.models import DeviceCalibrationCheck

pytestmark = pytest.mark.django_db
CHECKS = "/api/device-calibration-checks/"
REPORT = "/api/device-calibration-checks/report/"


def _post(client, cal, secs, **vals):
    body = {
        "device": str(cal.device.id),
        "measured_at": (cal.window_start + timedelta(seconds=secs)).isoformat(),
        "reference_device": "Omron HEM-7120",
        **vals,
    }
    response = client.post(CHECKS, data=body, content_type="application/json", **cal.nurse)
    assert response.status_code == 201, response.content
    return response.json()


def test_a_pulse_only_check_does_not_drop_the_windows_bp_pair(client, cal):
    _post(client, cal, 90, reference_systolic=124, reference_diastolic=80)
    _post(client, cal, 62, reference_heart_rate=80)
    counts = client.get(REPORT, **cal.nurse).json()["counts"]
    assert counts["bp_pairs"] == 1
    assert counts["heart_rate_pairs"] == 1


def test_one_woman_cannot_fill_the_sample(cal):
    org, device, model = cal.hospital.org, cal.device, cal.model
    now = timezone.now()
    rng = random.Random(1)
    rows = []
    for w in range(85):
        patient = onboard_patient(
            organization=org,
            patient_data={"first_name": "C", "last_name": f"W{w}"},
            pregnancy_data={"lmp": now.date() - timedelta(weeks=20)},
        )
        for k in range(171 if w == 0 else 1):
            diff = Decimal("0") if w == 0 else Decimal(str(round(rng.gauss(0, 15), 1)))
            rows.append(
                DeviceCalibrationCheck(
                    organization=org,
                    device=device,
                    patient=patient,
                    pregnancy=patient.current_pregnancy,
                    device_model=model,
                    firmware="2.4.1",
                    measured_at=now - timedelta(days=1, minutes=w * 1000 + k),
                    reference_device="Omron",
                    reference_systolic=120,
                    reference_diastolic=80,
                    match_status=DeviceCalibrationCheck.MATCH_MATCHED,
                    band_systolic=120 + diff,
                    band_diastolic=80 + diff,
                    diff_systolic=diff,
                    diff_diastolic=diff,
                )
            )
    DeviceCalibrationCheck.objects.bulk_create(rows)
    result = calibration.report(DeviceCalibrationCheck.objects.all())
    assert result["counts"]["bp_pairs"] == 3 + 84
    assert result["counts"]["bp_subjects"] == 1
    assert result["screening_result"] == calibration.SCREEN_INSUFFICIENT
