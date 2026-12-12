"""Phase 15: cuff calibration checks -- recording, matching to the band's
window, tenancy, voiding and the agreement report."""

import random
from datetime import timedelta
from decimal import Decimal

import pytest
from django.conf import settings
from django.utils import timezone

from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.modules.pregnancy.vitals import calibration
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceCalibrationCheck
from momcare_platform.modules.pregnancy.vitals.tests.api.test_phase5_my_device import (
    WINDOWS,
    handed_over,
    make_mother,
    window,
)

pytestmark = pytest.mark.django_db

CHECKS = "/api/device-calibration-checks/"
REPORT = "/api/device-calibration-checks/report/"


def _record(client, cal, headers=None, **overrides):
    body = {
        "device": str(cal.device.id),
        "measured_at": (cal.window_start + timedelta(seconds=90)).isoformat(),
        "reference_method": "automated_cuff",
        "reference_device": "Omron HEM-7120",
        "reference_systolic": 124,
        "reference_diastolic": 80,
        "reference_heart_rate": 80,
        "notes": "Seated, left arm, after 5 minutes rest.",
    }
    body.update(overrides)
    return client.post(CHECKS, data=body, content_type="application/json", **(headers or cal.nurse))


def test_a_cuff_check_is_matched_to_the_band_window_covering_it(client, cal):
    response = _record(client, cal)
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["match_status"] == "matched"
    assert body["window_start"] is not None
    assert (Decimal(body["band_systolic"]), Decimal(body["band_diastolic"])) == (Decimal("128"), Decimal("84"))
    # Band minus cuff.
    assert Decimal(body["diff_systolic"]) == 4 and Decimal(body["diff_diastolic"]) == 4
    assert Decimal(body["diff_heart_rate"]) == 2
    # The band's BP was measured 60 s into the window, the cuff at 90 s.
    assert body["bp_gap_seconds"] == -30
    assert body["firmware"] == "2.4.1" and body["device_model"] == str(cal.model.id)
    assert body["patient"] == str(cal.patient.id) and body["patient_name"]
    assert body["device_serial"] == "BAND-0001"


def test_a_check_with_no_window_yet_is_kept_and_matched_once_the_upload_arrives(client, cal):
    later = cal.window_start + timedelta(minutes=5)
    response = _record(client, cal, measured_at=(later + timedelta(seconds=30)).isoformat())
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["match_status"] == "no_window" and body["diff_systolic"] is None
    check_url = f"{CHECKS}{body['id']}/"

    still = client.post(f"{check_url}match/", **cal.nurse).json()
    assert still["match_status"] == "no_window"

    client.post(
        WINDOWS,
        data={"windows": [window(later, hr=90.0, bp=(140, 90))]},
        content_type="application/json",
        **cal.mine,
    )
    matched = client.post(f"{check_url}match/", **cal.nurse).json()
    assert matched["match_status"] == "matched" and Decimal(matched["diff_systolic"]) == 16


def test_no_wearer_no_check(client, cal):
    spare = Device.objects.create(organization=cal.hospital.org, serial_number="SPARE-1")
    response = _record(client, cal, device=str(spare.id))
    assert response.status_code == 400 and response.json()["code"] == "no_wearer"


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"reference_systolic": 120, "reference_diastolic": None}, "reference_diastolic"),
        ({"reference_systolic": 80, "reference_diastolic": 90}, "reference_systolic"),
        (
            {"reference_systolic": None, "reference_diastolic": None, "reference_heart_rate": None},
            "reference_systolic",
        ),
        ({"reference_systolic": 400}, "reference_systolic"),
        ({"reference_heart_rate": 5}, "reference_heart_rate"),
        ({"reference_device": ""}, "reference_device"),
        ({"reference_device": "!!!"}, "reference_device"),
        ({"reference_method": "finger"}, "reference_method"),
        # A callable, read when the test runs (a slow suite reached a value
        # computed at collection after it had stopped being in the future).
        ({"measured_at": lambda: (timezone.now() + timedelta(hours=1)).isoformat()}, "measured_at"),
    ],
)
def test_a_check_is_validated_before_anything_is_stored(client, cal, overrides, field):
    response = _record(client, cal, **{k: v() if callable(v) else v for k, v in overrides.items()})
    assert response.status_code == 400 and field in response.json(), response.content
    assert not DeviceCalibrationCheck.objects.exists()


def test_who_may_record_and_who_may_read(client, cal):
    created = _record(client, cal, headers=cal.provider)
    assert created.status_code == 201
    # The hospital admin oversees but does not take clinical measurements.
    assert _record(client, cal, headers=cal.staff).status_code == 403
    assert client.get(CHECKS, **cal.staff).status_code == 200
    assert client.get(REPORT, **cal.staff).status_code == 200
    # Her app never sees this.
    assert client.get(CHECKS, **cal.mine).status_code == 403
    assert _record(client, cal, headers=cal.mine).status_code == 403


def test_another_hospital_never_sees_or_touches_a_check_or_a_band(client, cal, make_hospital, make_staff, auth):
    check_id = _record(client, cal).json()["id"]
    other = make_hospital("Other Calibration Hospital")
    make_staff(other.org, settings.ROLE_NURSE, "othernurse@other-cal.test")
    theirs = auth("othernurse@other-cal.test")

    assert client.get(f"{CHECKS}{check_id}/", **theirs).status_code == 404
    assert client.post(f"{CHECKS}{check_id}/match/", **theirs).status_code == 404
    void = client.post(
        f"{CHECKS}{check_id}/void/", data={"reason": "Not ours"}, content_type="application/json", **theirs
    )
    assert void.status_code == 404
    assert client.get(CHECKS, **theirs).json()["count"] == 0
    assert client.get(REPORT, **theirs).json()["counts"]["checks"] == 0
    # Recording against a band of another hospital: not found.
    assert _record(client, cal, headers=theirs).status_code == 404
    assert DeviceCalibrationCheck.objects.count() == 1


def test_voiding_drops_a_check_from_every_report(client, cal):
    check_id = _record(client, cal).json()["id"]
    assert client.get(REPORT, **cal.nurse).json()["counts"]["bp_pairs"] == 1
    url = f"{CHECKS}{check_id}/void/"
    assert client.post(url, data={"reason": "no"}, content_type="application/json", **cal.nurse).status_code == 400
    voided = client.post(url, data={"reason": "Cuff on the wrong arm."}, content_type="application/json", **cal.nurse)
    assert voided.status_code == 200 and voided.json()["is_voided"] is True
    again = client.post(url, data={"reason": "Cuff on the wrong arm."}, content_type="application/json", **cal.nurse)
    assert again.status_code == 409
    report = client.get(REPORT, **cal.nurse).json()
    assert report["counts"]["bp_pairs"] == 0 and report["counts"]["voided"] == 1
    assert client.get(CHECKS, **cal.nurse).json()["count"] == 0
    assert client.get(f"{CHECKS}?include_voided=true", **cal.nurse).json()["count"] == 1
    assert client.post(f"{CHECKS}{check_id}/match/", **cal.nurse).status_code == 409


def test_a_few_pairs_never_pass(client, cal):
    _record(client, cal)
    report = client.get(f"{REPORT}?model={cal.model.id}&firmware=2.4.1", **cal.nurse).json()
    assert report["screening_result"] == "insufficient_data"
    assert report["systolic"]["criterion_1"]["met"] is None
    assert report["systolic"]["bias"] == 4.0 and report["systolic"]["sd"] is None
    assert report["standard"]["name"] == "ISO 81060-2:2018"
    assert "Not a formal validation" in report["standard"]["statement"]
    assert report["filters"] == {"model": str(cal.model.id), "firmware": "2.4.1", "device": None}
    assert client.get(f"{REPORT}?firmware=9.9", **cal.nurse).json()["counts"]["checks"] == 0
    assert client.get(f"{REPORT}?model=not-an-id", **cal.nurse).status_code == 400


def _bulk_checks(org, device, model, *, women: int, per_woman: int, sd: float, bias: float, firmware="2.4.1"):
    """Matched checks with known differences, straight into the table (the
    report's arithmetic is what is under test, not 255 HTTP round trips)."""
    rng = random.Random(15)
    now = timezone.now()
    rows = []
    for w in range(women):
        patient = onboard_patient(
            organization=org,
            patient_data={"first_name": "Calib", "last_name": f"Woman{w}"},
            pregnancy_data={"lmp": now.date() - timedelta(weeks=20)},
        )
        for k in range(per_woman):
            diff_s = Decimal(str(round(rng.gauss(bias, sd), 1)))
            diff_d = Decimal(str(round(rng.gauss(bias, sd), 1)))
            rows.append(
                DeviceCalibrationCheck(
                    organization=org,
                    device=device,
                    patient=patient,
                    pregnancy=patient.current_pregnancy,
                    device_model=model,
                    firmware=firmware,
                    measured_at=now - timedelta(days=1, minutes=w * 10 + k),
                    reference_device="Omron HEM-7120",
                    reference_systolic=120,
                    reference_diastolic=80,
                    match_status=DeviceCalibrationCheck.MATCH_MATCHED,
                    band_systolic=120 + diff_s,
                    band_diastolic=80 + diff_d,
                    diff_systolic=diff_s,
                    diff_diastolic=diff_d,
                )
            )
    DeviceCalibrationCheck.objects.bulk_create(rows)


def test_the_report_passes_and_fails_only_on_the_full_sample(client, cal, platform_admin):
    _bulk_checks(cal.hospital.org, cal.device, cal.model, women=85, per_woman=3, sd=3.0, bias=1.0)
    report = client.get(f"{REPORT}?model={cal.model.id}&firmware=2.4.1", **cal.nurse).json()
    assert report["counts"]["bp_pairs"] == 255 and report["counts"]["bp_subjects"] == 85
    assert report["systolic"]["criterion_1"]["met"] is True
    assert report["diastolic"]["criterion_1"]["met"] is True
    assert report["screening_result"] == "pass"
    assert abs(report["systolic"]["bias"] - 1.0) < 0.6 and report["systolic"]["sd"] < 4

    # The same model on another firmware, with a wide spread: fails.
    _bulk_checks(cal.hospital.org, cal.device, cal.model, women=85, per_woman=3, sd=12.0, bias=0.0, firmware="2.5.0")
    wide = client.get(f"{REPORT}?model={cal.model.id}&firmware=2.5.0", **cal.nurse).json()
    assert wide["screening_result"] == "fail" and wide["systolic"]["criterion_1"]["met"] is False

    # The platform sees the same evidence across hospitals, as counts only.
    platform = client.get(
        f"/api/platform-admin/device-models/{cal.model.id}/calibration-report/?firmware=2.4.1", **platform_admin
    ).json()
    assert platform["screening_result"] == "pass" and platform["counts"]["hospitals"] == 1
    assert platform["firmware_pooled"] is False
    assert {row["firmware"] for row in platform["firmware_seen"]} == {"2.4.1", "2.5.0"}
    flat = str(platform)
    assert str(cal.patient.id) not in flat and str(cal.hospital.org.id) not in flat
    pooled = client.get(f"/api/platform-admin/device-models/{cal.model.id}/calibration-report/", **platform_admin)
    assert pooled.json()["firmware_pooled"] is True and pooled.json()["counts"]["bp_pairs"] == 510


def test_only_the_platform_admin_reads_the_cross_hospital_report(client, cal):
    url = f"/api/platform-admin/device-models/{cal.model.id}/calibration-report/"
    assert client.get(url, **cal.staff).status_code == 403
    assert client.get(url, **cal.nurse).status_code == 403


def test_the_check_survives_her_band_being_reassigned(client, cal, make_hospital):
    """Copies, not joins: the check keeps the band's values even after the
    band leaves her and goes to someone else."""
    check_id = _record(client, cal).json()["id"]
    other_mother = make_mother(cal.hospital, "second@band.test", first_name="Sana")
    client.post("/api/my-device/unpair/", **cal.mine)
    handed_over(Device.objects.get(pk=cal.device.pk), other_mother.current_pregnancy)
    body = client.get(f"{CHECKS}{check_id}/", **cal.nurse).json()
    assert body["patient"] == str(cal.patient.id) and Decimal(body["diff_systolic"]) == 4


def test_report_service_counts_unmatched_but_never_compares_them(cal):
    DeviceCalibrationCheck.objects.create(
        organization=cal.hospital.org,
        device=cal.device,
        patient=cal.patient,
        pregnancy=cal.pregnancy,
        measured_at=timezone.now() - timedelta(hours=1),
        reference_device="Omron",
        reference_systolic=120,
        reference_diastolic=80,
    )
    report = calibration.report(DeviceCalibrationCheck.objects.all())
    assert report["counts"]["unmatched"] == 1 and report["counts"]["bp_pairs"] == 0
    assert report["systolic"]["bias"] is None
