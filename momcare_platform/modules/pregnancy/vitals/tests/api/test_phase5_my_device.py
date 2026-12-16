"""Her band, from her app (Phase 5): pairing, window uploads, status pings.

Every route resolves through HER active pregnancy at HER hospital, so the
tests are mostly about what she can NOT reach: a band of another hospital or
of another woman, uploads before enrolment or pairing, and a previous
wearer's buffered data.
"""

import gzip
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.conf import settings
from django.utils import timezone

from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.vitals import simulator
from momcare_platform.modules.pregnancy.vitals.api.device_views import DeviceUploadThrottle
from momcare_platform.modules.pregnancy.vitals.devices import check_device_offline
from momcare_platform.modules.pregnancy.vitals.models import (
    Device,
    DeviceEvent,
    DeviceModel,
    RiskAssessment,
    VitalReading,
)
from momcare_platform.modules.pregnancy.vitals.services import assign_device

pytestmark = pytest.mark.django_db

PASSWORD = "MotherPass!2026"
PAIR = "/api/my-device/pair/"
MINE = "/api/my-device/"
WINDOWS = "/api/my-device/windows/"
STATUS = "/api/my-device/status/"


def make_mother(hospital, email, first_name="Ayesha"):
    patient = onboard_patient(
        organization=hospital.org,
        patient_data={"first_name": first_name, "last_name": "Bibi"},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=24)},
    )
    user = User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name=first_name,
        last_name="Bibi",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
    )
    user.organization = hospital.org
    user.is_email_verified = True
    user.save(update_fields=["organization", "is_email_verified", "updated_at"])
    patient.user = user
    patient.save(update_fields=["user", "updated_at"])
    return patient


def handed_over(device, pregnancy, *, ago=timedelta(days=2)):
    """The hospital gave her the band ``ago``."""
    assign_device(device=device, pregnancy=pregnancy)
    Device.objects.filter(pk=device.pk).update(assigned_at=timezone.now() - ago)
    device.refresh_from_db()
    return device


def window(start, *, hr=82.0, bp=None, **extra):
    body = {
        "window_start": start.isoformat(),
        "samples": {
            "heart_rate": [hr] * 300,
            "spo2": [98] * 300,
            "temperature": [36.8] * 300,
            "respiratory_rate": [16] * 300,
        },
        "bp": [],
        "stress_score": 3,
        "activity_score": 5,
        "steps": 120,
        "sleep_minutes": 0,
    }
    if bp:
        body["bp"] = [
            {"systolic": bp[0], "diastolic": bp[1], "measured_at": (start + timedelta(seconds=60)).isoformat()},
        ]
    body.update(extra)
    return body


def starts(n, *, end=None):
    return [s for s in simulator.window_starts(n, end=end or timezone.now())]


@pytest.fixture
def setup(make_hospital, auth):
    hospital = make_hospital("Band Hospital")
    patient = make_mother(hospital, "mother@band.test")
    device = Device.objects.create(organization=hospital.org, serial_number="BAND-0001")
    handed_over(device, patient.current_pregnancy)
    return type(
        "S",
        (),
        {
            "hospital": hospital,
            "patient": patient,
            "pregnancy": patient.current_pregnancy,
            "device": device,
            "mine": auth("mother@band.test", PASSWORD),
            "staff": auth(hospital.admin.email),
        },
    )()


def pair(client, setup, serial="BAND-0001"):
    return client.post(PAIR, data={"serial_number": serial}, content_type="application/json", **setup.mine)


def upload(client, headers, windows, **extra):
    return client.post(
        WINDOWS, data=json.dumps({"windows": windows}), content_type="application/json", **headers, **extra
    )


# -- pairing ------------------------------------------------------------------


def test_she_pairs_the_band_her_hospital_handed_her(client, setup):
    response = pair(client, setup)

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["enrolled"] is True
    assert body["device"]["serial_number"] == "BAND-0001"
    assert body["device"]["is_paired"] is True
    assert body["device"]["unverified_device"] is True
    assert body["warning"]
    assert "notes" not in body["device"] and "acquisition" not in body["device"]
    assert DeviceEvent.objects.filter(device=setup.device, event_type=DeviceEvent.TYPE_PAIRED).count() == 1
    # Pairing twice is harmless.
    assert pair(client, setup).status_code == 200
    assert DeviceEvent.objects.filter(device=setup.device, event_type=DeviceEvent.TYPE_PAIRED).count() == 1


def test_she_can_claim_a_band_from_the_shelf_by_serial(client, setup, make_hospital):
    client.post("/api/my-device/unpair/", **setup.mine)
    Device.objects.create(organization=setup.hospital.org, serial_number="SHELF-77")

    response = pair(client, setup, serial=" shelf-77 ")

    assert response.status_code == 200, response.content
    device = Device.objects.get(serial_number="SHELF-77")
    assert device.assigned_pregnancy_id == setup.pregnancy.id and device.paired_at is not None


def test_one_band_per_pregnancy(client, setup):
    Device.objects.create(organization=setup.hospital.org, serial_number="SECOND-1")

    response = pair(client, setup, serial="SECOND-1")

    assert response.status_code == 409
    assert "BAND-0001" in response.json()["detail"]


def test_bands_she_cannot_claim_all_look_the_same(client, setup, make_hospital):
    other = make_hospital("Other Band Hospital")
    Device.objects.create(organization=other.org, serial_number="THEIRS-1")
    neighbour = make_mother(setup.hospital, "neighbour@band.test", first_name="Sana")
    handed_over(
        Device.objects.create(organization=setup.hospital.org, serial_number="HERS-1"), neighbour.current_pregnancy
    )
    Device.objects.create(organization=setup.hospital.org, serial_number="BROKEN-1", status=Device.STATUS_FAULTY)
    client.post("/api/my-device/unpair/", **setup.mine)

    answers = {serial: pair(client, setup, serial=serial) for serial in ("THEIRS-1", "HERS-1", "BROKEN-1", "NOPE")}

    assert {r.status_code for r in answers.values()} == {404}
    assert len({r.json()["detail"] for r in answers.values()}) == 1


def test_pairing_and_uploading_need_her_enrolled_pregnancy(client, make_hospital, auth):
    hospital = make_hospital("Unenrolled Hospital")
    user = User.objects.create_user(
        email="applicant@band.test",
        password=PASSWORD,
        first_name="Nadia",
        last_name="Bibi",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
    )
    user.is_email_verified = True
    user.save(update_fields=["is_email_verified", "updated_at"])
    Device.objects.create(organization=hospital.org, serial_number="SHELF-9")
    headers = auth(user.email, PASSWORD)

    assert client.get(MINE, **headers).json() == {
        "enrolled": False,
        "pregnancy_id": None,
        "device": None,
        "warning": None,
        "notices": [],
    }
    assert (
        client.post(PAIR, data={"serial_number": "SHELF-9"}, content_type="application/json", **headers).status_code
        == 403
    )
    response = upload(client, headers, [window(starts(1)[0])])
    assert response.status_code == 403
    assert response.json()["code"] == "enrolment_required"


def test_an_ended_pregnancy_is_not_enrolment(client, setup):
    pair(client, setup)
    setup.pregnancy.status = "delivered"
    setup.pregnancy.save(update_fields=["status"])

    assert upload(client, setup.mine, [window(starts(1)[0])]).status_code == 403


def test_staff_and_other_roles_cannot_use_her_routes(client, setup):
    for path in (MINE, PAIR, WINDOWS, STATUS, "/api/my-device/unpair/"):
        method = client.get if path == MINE else client.post
        assert method(path, **setup.staff).status_code == 403


# -- uploads ------------------------------------------------------------------


def test_uploads_need_a_paired_band(client, setup):
    response = upload(client, setup.mine, [window(starts(1)[0])])
    assert response.status_code == 404
    assert response.json()["code"] == "no_paired_band"


def test_one_window_becomes_one_scored_device_reading(client, setup):
    pair(client, setup)
    start = starts(1)[0]
    payload = window(start, hr=84.0, bp=(118, 76))
    payload["samples"]["heart_rate"] = [84.0] * 200 + [109.5] * 100  # median 84, mean 92.5

    response = upload(client, setup.mine, [payload])

    assert response.status_code == 201, response.content
    body = response.json()
    assert body["created"] == 1 and body["duplicates"] == 0
    result = body["results"][0]
    assert result["status"] == "created" and result["window_quality"] == "complete"
    reading = VitalReading.objects.get(pk=result["reading_id"])
    assert reading.source == VitalReading.SOURCE_DEVICE
    assert reading.device_id == setup.device.id and reading.pregnancy_id == setup.pregnancy.id
    assert reading.heart_rate == 84
    assert reading.body_temp_f == pytest.approx(Decimal("98.24"))
    assert reading.window_start == start and reading.window_end == start + timedelta(minutes=5)
    assert reading.recorded_at == reading.window_end
    assert reading.sample_counts["heart_rate"]["usable"] == 300
    assert reading.steps == 120 and reading.unverified_device is True
    assessment = RiskAssessment.objects.get(reading=reading)
    assert str(assessment.pk) == result["risk_assessment_id"]
    assert result["final_risk_level"] == assessment.final_risk_level
    setup.device.refresh_from_db()
    assert setup.device.last_data_at == reading.window_end
    assert setup.device.connection_status == Device.CONNECTION_CONNECTED


def test_a_replayed_window_returns_the_stored_result_without_a_duplicate(client, setup):
    pair(client, setup)
    batch = [window(s) for s in starts(3)]
    first = upload(client, setup.mine, batch).json()

    again = upload(client, setup.mine, batch)

    assert again.status_code == 200
    body = again.json()
    assert body["created"] == 0 and body["duplicates"] == 3
    assert [r["reading_id"] for r in body["results"]] == [r["reading_id"] for r in first["results"]]
    assert [r["risk_assessment_id"] for r in body["results"]] == [r["risk_assessment_id"] for r in first["results"]]
    assert VitalReading.objects.filter(device=setup.device).count() == 3
    assert RiskAssessment.objects.filter(pregnancy=setup.pregnancy).count() == 3


def test_out_of_order_windows_each_get_their_own_row_and_score(client, setup):
    pair(client, setup)
    s1, s2, s3 = starts(3)
    upload(client, setup.mine, [window(s3)])
    upload(client, setup.mine, [window(s1), window(s2)])

    readings = VitalReading.objects.filter(device=setup.device).order_by("recorded_at")
    assert [r.window_start for r in readings] == [s1, s2, s3]
    for reading in readings:
        assert RiskAssessment.objects.filter(reading=reading).count() == 1
    setup.device.refresh_from_db()
    # A late, older window never moves "last data" backwards.
    assert setup.device.last_data_at == s3 + timedelta(minutes=5)


def test_too_few_usable_seconds_leave_the_vital_empty_and_say_why(client, setup):
    pair(client, setup)
    payload = window(starts(1)[0])
    payload["samples"]["heart_rate"] = [80.0] * 100 + [None] * 150 + [400.0] * 50

    result = upload(client, setup.mine, [payload]).json()["results"][0]

    reading = VitalReading.objects.get(pk=result["reading_id"])
    assert reading.heart_rate is None
    assert reading.window_quality == VitalReading.QUALITY_PARTIAL
    assert reading.sample_counts["heart_rate"] == {
        "slots": 300,
        "received": 150,
        "usable": 100,
        "implausible": 50,
        "used": False,
    }


def test_an_empty_window_is_kept_but_never_scored(client, setup):
    # With a date of birth the model could score her age alone -- which is
    # exactly the judgement about an unmeasured moment this must not make.
    setup.patient.date_of_birth = timezone.now().date() - timedelta(days=365 * 28)
    setup.patient.save(update_fields=["date_of_birth"])
    pair(client, setup)
    payload = {"window_start": starts(1)[0].isoformat(), "samples": {"heart_rate": [None] * 300}}

    result = upload(client, setup.mine, [payload]).json()["results"][0]

    assert result["window_quality"] == "empty" and result["risk_assessment_id"] is None
    assert not RiskAssessment.objects.filter(pregnancy=setup.pregnancy).exists()
    setup.patient.refresh_from_db()
    assert setup.patient.last_reading_at is None


def test_windows_from_before_she_had_the_band_or_from_the_future_are_rejected(client, setup):
    pair(client, setup)
    old = setup.device.assigned_at - timedelta(minutes=10)
    future = timezone.now() + timedelta(minutes=30)

    body = upload(client, setup.mine, [window(old), window(future), window(starts(1)[0])]).json()

    assert [r["status"] for r in body["results"]] == ["rejected", "rejected", "created"]
    assert VitalReading.objects.filter(device=setup.device).count() == 1


def test_the_unverified_flag_follows_the_band_model(client, setup):
    pair(client, setup)
    s1, s2, s3 = starts(3)
    validated = DeviceModel.objects.create(manufacturer="Acme", model_name="Pulse 2", clinically_validated=True)
    unvalidated = DeviceModel.objects.create(manufacturer="Acme", model_name="Pulse Lite")

    Device.objects.filter(pk=setup.device.pk).update(model=validated)
    assert upload(client, setup.mine, [window(s1)]).json()["results"][0]["unverified_device"] is False
    assert client.get(MINE, **setup.mine).json()["warning"] is None

    Device.objects.filter(pk=setup.device.pk).update(model=unvalidated)
    assert upload(client, setup.mine, [window(s2)]).json()["results"][0]["unverified_device"] is True

    validated.is_active = False
    validated.save()
    Device.objects.filter(pk=setup.device.pk).update(model=validated)
    assert upload(client, setup.mine, [window(s3)]).json()["results"][0]["unverified_device"] is True


def test_gzip_bodies_are_accepted_and_bombs_refused(client, setup):
    pair(client, setup)
    body = gzip.compress(json.dumps({"windows": [window(starts(1)[0])]}).encode())

    response = client.post(
        WINDOWS, data=body, content_type="application/json", HTTP_CONTENT_ENCODING="gzip", **setup.mine
    )
    assert response.status_code == 201, response.content

    bomb = gzip.compress(b'{"windows": [' + b" " * (3 * 1024 * 1024) + b"]}")
    assert len(bomb) < 10_000
    response = client.post(
        WINDOWS, data=bomb, content_type="application/json", HTTP_CONTENT_ENCODING="gzip", **setup.mine
    )
    assert response.status_code == 413

    response = client.post(
        WINDOWS, data=b"not gzip", content_type="application/json", HTTP_CONTENT_ENCODING="gzip", **setup.mine
    )
    assert response.status_code == 400


def test_nan_is_refused(client, setup):
    pair(client, setup)
    start = starts(1)[0].isoformat()
    raw = '{"windows": [{"window_start": "' + start + '", "samples": {"heart_rate": [NaN]}}]}'
    response = client.post(WINDOWS, data=raw, content_type="application/json", **setup.mine)
    assert response.status_code == 400


def test_uploads_are_throttled_per_band(client, setup, monkeypatch):
    pair(client, setup)
    monkeypatch.setattr(DeviceUploadThrottle, "THROTTLE_RATES", {"device_upload": "2/hour"})
    s1, s2, s3 = starts(3)

    assert upload(client, setup.mine, [window(s1)]).status_code == 201
    assert upload(client, setup.mine, [window(s2)]).status_code == 201
    assert upload(client, setup.mine, [window(s3)]).status_code == 429


def test_she_reaches_only_her_own_band(client, setup, auth):
    pair(client, setup)
    neighbour = make_mother(setup.hospital, "neighbour2@band.test", first_name="Sana")
    headers = auth("neighbour2@band.test", PASSWORD)

    mine = client.get(MINE, **setup.mine).json()
    assert mine["pregnancy_id"] == str(setup.pregnancy.id) and mine["device"]["serial_number"] == "BAND-0001"
    body = client.get(MINE, **headers).json()
    assert body["enrolled"] is True and body["device"] is None
    assert body["pregnancy_id"] == str(neighbour.current_pregnancy.id)
    # Her upload has no band to land on -- never on the first woman's.
    assert upload(client, headers, [window(starts(1)[0])]).status_code == 404
    assert not VitalReading.objects.filter(pregnancy=neighbour.current_pregnancy).exists()
    # And she cannot read the first woman's readings either.
    url = f"/api/pregnancies/{setup.pregnancy.id}/my-readings/"
    assert client.get(url, **headers).status_code == 404


def test_she_still_cannot_type_a_reading(client, setup):
    response = client.post(
        f"/api/pregnancies/{setup.pregnancy.id}/readings/",
        data={"source": "device", "heart_rate": "80"},
        content_type="application/json",
        **setup.mine,
    )
    assert response.status_code == 403


# -- status, notices, unpair ----------------------------------------------------


def test_low_battery_opens_one_notice_and_charging_resolves_it(client, setup):
    pair(client, setup)

    def ping(pct):
        return client.post(
            STATUS,
            data={"battery_pct": pct, "firmware": "1.4.2", "connected": True},
            content_type="application/json",
            **setup.mine,
        )

    body = ping(15).json()
    assert [n["type"] for n in body["notices"]] == ["low_battery"]
    assert body["device"]["battery_pct"] == 15 and body["device"]["firmware"] == "1.4.2"
    ping(12)
    assert DeviceEvent.objects.filter(device=setup.device, event_type="low_battery").count() == 1
    # Phase 7: one heads-up in her feed for the one open notice.
    assert Notification.objects.filter(notification_type="device_low_battery").count() == 1

    assert ping(80).json()["notices"] == []
    assert DeviceEvent.objects.get(device=setup.device, event_type="low_battery").resolved_at is not None
    assert ping(101).status_code == 400


def test_a_fresh_pairing_is_not_read_as_silence_from_an_older_sync(client, setup):
    """Review batch 44: the band kept its last sync from before it was
    returned, and Coalesce preferred it over the new pairing time, so the
    next sweep told her (and her care team) the band had been silent."""
    Device.objects.filter(pk=setup.device.pk).update(last_data_at=timezone.now() - timedelta(days=3))
    pair(client, setup)
    assert check_device_offline() == 0
    assert not DeviceEvent.objects.filter(device=setup.device, event_type="offline").exists()


def test_no_data_for_4_hours_tells_her_and_the_care_team_once(client, setup):
    pair(client, setup)
    # Paired 6 h ago, last data 5 h ago: a real silence (batch 44: the newer
    # of the two counts, so the pairing must be older than the cutoff too).
    Device.objects.filter(pk=setup.device.pk).update(
        paired_at=timezone.now() - timedelta(hours=6), last_data_at=timezone.now() - timedelta(hours=5)
    )

    assert check_device_offline() == 1
    assert check_device_offline() == 0

    notices = client.get(MINE, **setup.mine).json()["notices"]
    assert [n["type"] for n in notices] == ["offline"]
    # Phase 7: per person. No care team is assigned here, so the hospital's
    # administrator is told; she gets one in her own feed too.
    staff_note = Notification.objects.get(recipient=setup.hospital.admin, notification_type="device_offline")
    assert staff_note.target == {"kind": "patient", "id": str(setup.patient.id)}
    feed = client.get("/api/notifications/", **setup.staff)
    assert any(n["id"] == str(staff_note.id) for n in feed.json()["results"])
    her_feed = client.get("/api/my-notifications/", **setup.mine).json()["results"]
    assert [n["notification_type"] for n in her_feed] == ["device_offline"]

    upload(client, setup.mine, [window(starts(1)[0])])
    assert client.get(MINE, **setup.mine).json()["notices"] == []


def test_a_recent_band_is_not_offline(setup):
    Device.objects.filter(pk=setup.device.pk).update(paired_at=timezone.now(), last_data_at=timezone.now())
    assert check_device_offline() == 0


def test_unpair_releases_the_band_and_keeps_her_readings(client, setup):
    pair(client, setup)
    upload(client, setup.mine, [window(starts(1)[0])])

    response = client.post("/api/my-device/unpair/", **setup.mine)

    assert response.status_code == 200 and response.json()["device"] is None
    setup.device.refresh_from_db()
    assert setup.device.status == Device.STATUS_RETURNED and setup.device.paired_at is None
    assert VitalReading.objects.filter(device=setup.device).count() == 1
    assert client.post("/api/my-device/unpair/", **setup.mine).status_code == 404
    # She can pair it again.
    assert pair(client, setup).status_code == 200


# -- the simulator, end to end ----------------------------------------------------


def test_the_simulator_drives_a_high_alert_end_to_end(client, setup):
    pair(client, setup)
    windows = simulator.generate("gradual_hypertension", 24)
    for batch in simulator.upload_plan("gradual_hypertension", windows):
        assert upload(client, setup.mine, batch).status_code == 201

    alert = Alert.objects.get(pregnancy=setup.pregnancy, status__in=Alert.LIVE_STATUSES)
    assert alert.level == Alert.LEVEL_HIGH
    assert VitalReading.objects.filter(device=setup.device).count() == 24
    latest = RiskAssessment.objects.filter(pregnancy=setup.pregnancy).order_by("-reading__recorded_at").first()
    assert latest is not None and latest.final_risk_level == RiskAssessment.LEVEL_HIGH


def test_the_out_of_order_and_offline_scenarios_store_each_window_once(client, setup):
    pair(client, setup)
    windows = simulator.generate("offline_buffering", 30)
    statuses = []
    for batch in simulator.upload_plan("offline_buffering", windows):
        statuses += [r["status"] for r in upload(client, setup.mine, batch).json()["results"]]
    assert statuses.count("created") == 30
    assert statuses.count("duplicate") == len(simulator.upload_plan("offline_buffering", windows)[-1])
    assert VitalReading.objects.filter(device=setup.device).count() == 30


def test_an_impossible_window_time_is_a_400_and_a_bp_with_one_is_dropped(client, setup):
    """Well formed but no such moment (30 Feb, hour 25): parse_datetime raised
    ValueError, a 500 for the whole batch."""
    pair(client, setup)
    bad = window(starts(1)[0])
    bad["window_start"] = "2026-02-30T10:00:00+00:00"
    assert upload(client, setup.mine, [bad]).status_code == 400

    good = window(starts(1)[0], bp=(118, 76))
    good["bp"][0]["measured_at"] = "2026-12-11T25:00:00+00:00"
    response = upload(client, setup.mine, [good])
    assert response.status_code == 201, response.content


# -- review fixes (12 Dec 2026) --------------------------------------------------


def test_an_impossible_window_start_or_huge_number_is_a_400_not_a_500(client, setup):
    pair(client, setup)
    far = upload(client, setup.mine, [{"window_start": "9999-12-31T23:58:00+00:00"}])
    assert far.status_code == 400, far.content

    start = starts(1)[0]
    huge = window(start)
    huge["bp"] = [{"systolic": 10**400, "diastolic": 80, "measured_at": (start + timedelta(seconds=60)).isoformat()}]
    response = upload(client, setup.mine, [huge])
    assert response.status_code in (200, 201), response.content
    reading = VitalReading.objects.get(device=setup.device, window_start=start)
    assert reading.systolic_bp is None


def test_taking_the_band_back_ends_its_notices_so_the_next_wearer_gets_her_own(client, setup, make_hospital):
    pair(client, setup)
    Device.objects.filter(pk=setup.device.pk).update(
        paired_at=timezone.now() - timedelta(hours=6), last_data_at=timezone.now() - timedelta(hours=5)
    )
    assert check_device_offline() == 1

    response = client.delete(f"/api/pregnancies/{setup.pregnancy.id}/device/", **setup.staff)
    assert response.status_code == 200, response.content
    assert not DeviceEvent.objects.filter(device=setup.device, event_type="offline", resolved_at=None).exists()
    # Review batch 44: the staff take-back is in the band's history too.
    unpaired = DeviceEvent.objects.get(device=setup.device, event_type="unpaired")
    assert unpaired.pregnancy_id == setup.pregnancy.id and unpaired.actor_id is not None

    second = make_mother(setup.hospital, "second@band.test", first_name="Sana")
    setup.device.refresh_from_db()
    handed_over(setup.device, second.current_pregnancy)
    Device.objects.filter(pk=setup.device.pk).update(
        paired_at=timezone.now() - timedelta(hours=6), last_data_at=timezone.now() - timedelta(hours=5)
    )
    assert check_device_offline() == 1
    assert DeviceEvent.objects.filter(
        device=setup.device, event_type="offline", resolved_at=None, pregnancy=second.current_pregnancy
    ).exists()


def test_coverage_months_must_be_ascii_digits(client, setup):
    response = client.get(f"/api/devices/{setup.device.id}/coverage/?months=%C2%B2", **setup.staff)
    assert response.status_code == 400, response.content


def test_a_band_silent_again_after_data_returned_gets_a_new_notice(client, setup):
    """The idempotency exclude matched the resolved offline notice and the open
    "paired" event as one: after her first silence ended, a second one was
    never reported."""
    pair(client, setup)
    Device.objects.filter(pk=setup.device.pk).update(
        paired_at=timezone.now() - timedelta(hours=6), last_data_at=timezone.now() - timedelta(hours=5)
    )
    assert check_device_offline() == 1
    upload(client, setup.mine, [window(starts(1)[0])])  # data again: the notice ends
    assert client.get(MINE, **setup.mine).json()["notices"] == []

    Device.objects.filter(pk=setup.device.pk).update(
        paired_at=timezone.now() - timedelta(hours=6), last_data_at=timezone.now() - timedelta(hours=5)
    )
    assert check_device_offline() == 1


def test_a_window_overlapping_a_stored_one_is_refused_not_scored_again(client, setup):
    """A window shifted by seconds was a new idempotency key: every shift became
    another stored, scored reading of the same minutes (12 Dec 2026)."""
    pair(client, setup)
    [start] = starts(1)
    upload(client, setup.mine, [window(start)])

    body = upload(client, setup.mine, [window(start + timedelta(seconds=1))]).json()

    assert body["results"][0]["status"] == "rejected", body
    assert VitalReading.objects.filter(device=setup.device).count() == 1
