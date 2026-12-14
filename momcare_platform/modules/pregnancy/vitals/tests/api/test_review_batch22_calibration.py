"""Review batch 22: cuff calibration and the approved-model list.

Each test failed before its fix:
- three cuff readings during one band window counted as three pairs (85 band
  values passed the 255-pair gate);
- a window made before the band reported firmware was filed under the
  band's current firmware;
- a re-match running beside a void wrote the void back to empty;
- the same check submitted twice was stored twice;
- a check before the band was put on her named her as the wearer;
- ``validated_firmware`` sent as input was silently ignored (200);
- the replay command crashed on millisecond timestamps, a trailing comma and
  a 400-digit number.
"""

import io
import uuid
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.modules.pregnancy.vitals import calibration
from momcare_platform.modules.pregnancy.vitals.models import (
    Device,
    DeviceCalibrationCheck,
    DeviceModel,
    VitalReading,
)
from momcare_platform.modules.pregnancy.vitals.tests.api.test_phase5_my_device import WINDOWS, window
from momcare_platform.modules.pregnancy.vitals.tests.api.test_phase15_calibration import CHECKS, REPORT, _record

pytestmark = pytest.mark.django_db


def test_cuff_readings_during_one_band_window_are_one_pair(client, cal):
    """85 women, 3 cuff readings each during one band window: 85 band
    measurements, not 255. The gate must not pass."""
    now = timezone.now()
    rows = []
    for w in range(85):
        patient = onboard_patient(
            organization=cal.hospital.org,
            patient_data={"first_name": "Same", "last_name": f"Window{w}"},
            pregnancy_data={"lmp": now.date() - timedelta(weeks=20)},
        )
        band_window = uuid.uuid4()
        for k in range(3):
            rows.append(
                DeviceCalibrationCheck(
                    organization=cal.hospital.org,
                    device=cal.device,
                    patient=patient,
                    pregnancy=patient.current_pregnancy,
                    device_model=cal.model,
                    firmware="2.4.1",
                    measured_at=now - timedelta(days=1, minutes=w * 10 + k),
                    reference_device="Omron HEM-7120",
                    reference_systolic=120,
                    reference_diastolic=80,
                    match_status=DeviceCalibrationCheck.MATCH_MATCHED,
                    band_reading_id=band_window,
                    band_systolic=121,
                    band_diastolic=81,
                    diff_systolic=1 + k,
                    diff_diastolic=1,
                    bp_gap_seconds=[90, 10, 200][k],
                )
            )
    DeviceCalibrationCheck.objects.bulk_create(rows)

    report = client.get(f"{REPORT}?model={cal.model.id}&firmware=2.4.1", **cal.nurse).json()
    assert report["counts"]["bp_pairs"] == 85
    assert report["counts"]["same_window"] == 170
    assert report["counts"]["matched"] == 255
    assert report["screening_result"] == "insufficient_data"
    # The cuff reading closest to the band's own measurement is the one kept
    # (the second of each three, 10 s apart: difference 2).
    assert report["systolic"]["bias"] == 2.0


def test_an_old_window_keeps_its_own_unknown_firmware(client, cal):
    # The fixture's window, as if uploaded before the band reported any firmware.
    VitalReading.objects.filter(device=cal.device).update(device_firmware="")
    body = _record(client, cal).json()
    assert body["match_status"] == "matched"
    assert body["firmware"] == ""
    report = client.get(f"{REPORT}?model={cal.model.id}&firmware=2.4.1", **cal.nurse).json()
    assert report["counts"]["bp_pairs"] == 0


def test_a_rematch_beside_a_void_never_undoes_it(client, cal):
    later = cal.window_start + timedelta(minutes=5)
    check_id = _record(client, cal, measured_at=(later + timedelta(seconds=30)).isoformat()).json()["id"]
    stale = DeviceCalibrationCheck.objects.get(pk=check_id)  # read before the void commits
    voided = client.post(
        f"{CHECKS}{check_id}/void/", data={"reason": "Wrong arm"}, content_type="application/json", **cal.nurse
    )
    assert voided.status_code == 200
    client.post(WINDOWS, data={"windows": [window(later, bp=(140, 90))]}, content_type="application/json", **cal.mine)

    with pytest.raises(calibration.CalibrationError) as refused:
        calibration.rematch(stale, VitalReading.objects.all())
    assert refused.value.code == "voided"
    assert DeviceCalibrationCheck.objects.get(pk=check_id).voided_at is not None


def test_the_same_check_submitted_twice_is_stored_once(client, cal):
    assert _record(client, cal).status_code == 201
    again = _record(client, cal)
    assert again.status_code == 409 and again.json()["code"] == "duplicate_check"
    assert DeviceCalibrationCheck.objects.count() == 1


def test_a_moment_before_the_band_was_put_on_her_names_no_wearer(client, cal):
    Device.objects.filter(pk=cal.device.pk).update(assigned_at=timezone.now() - timedelta(hours=1))
    response = _record(client, cal, measured_at=(timezone.now() - timedelta(days=2)).isoformat())
    assert response.status_code == 400 and response.json()["code"] == "no_wearer"
    assert not DeviceCalibrationCheck.objects.exists()


@pytest.mark.parametrize("method", ["post", "patch"])
def test_validated_firmware_is_never_input(client, platform_admin, method):
    model = DeviceModel.objects.create(manufacturer="Acme", model_name="Pulse 4")
    url = "/api/platform-admin/device-models/" + (f"{model.id}/" if method == "patch" else "")
    body = {"manufacturer": "Acme", "model_name": "Pulse 5", "validated_firmware": ["2.4.1"]}
    response = getattr(client, method)(url, data=body, content_type="application/json", **platform_admin)
    assert response.status_code == 400 and "validated_firmware" in response.json(), response.content
    model.refresh_from_db()
    assert model.validated_firmware == []


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        ("ms.csv", "timestamp,heart_rate\n1764561601000,80\n1764561602000,81\n", "milliseconds"),
        ("mixed.csv", "timestamp,heart_rate\n1764561601,80\n1764561602000,81\n", "milliseconds"),
        ("huge.json", '[{"timestamp": 1' + "0" * 400 + ', "heart_rate": 80}]', "too large"),
    ],
)
def test_the_replay_command_refuses_odd_files_cleanly(tmp_path, name, text, message):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    with pytest.raises(CommandError, match=message):
        call_command("replay_band_recording", str(path), stdout=io.StringIO())


def test_the_replay_command_reads_a_trailing_comma_and_a_huge_value(tmp_path):
    start = 1764561600  # 2025-12-01 04:00 UTC, on a 5-minute boundary
    lines = ["timestamp,heart_rate,battery"] + [f"{start + i},80,50," for i in range(300)]
    path = tmp_path / "trailing.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = io.StringIO()
    call_command("replay_band_recording", str(path), stdout=out)
    assert "Ignored columns: battery" in out.getvalue()

    rows = ",".join(f'{{"timestamp": {start + i}, "heart_rate": 1{"0" * 400}}}' for i in range(3))
    json_path = tmp_path / "huge-value.json"
    json_path.write_text(f"[{rows}]", encoding="utf-8")
    out = io.StringIO()
    call_command("replay_band_recording", str(json_path), "--json", stdout=out)
    assert '"unparseable_values": 3' in out.getvalue()
