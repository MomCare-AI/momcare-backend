"""Phase 15: firmware / hardware / app version reporting from her app, and the
``unverified_device`` flag following the approved firmware list."""

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.modules.pregnancy.vitals.models import (
    Device,
    DeviceEvent,
    DeviceModel,
    DeviceModelValidation,
    VitalReading,
)
from momcare_platform.modules.pregnancy.vitals.tests.api.test_phase5_my_device import (
    MINE,
    PAIR,
    STATUS,
    WINDOWS,
    pair,
    starts,
    window,
)

pytestmark = pytest.mark.django_db


def _post(client, url, body, headers):
    return client.post(url, data=body, content_type="application/json", **headers)


def _validated_model(firmware: str) -> DeviceModel:
    model = DeviceModel.objects.create(manufacturer="Acme", model_name="Pulse 3")
    DeviceModelValidation.objects.create(
        device_model=model,
        firmware_version=firmware,
        evidence_kind=DeviceModelValidation.EVIDENCE_PUBLISHED_STUDY,
        evidence_reference="Test study, test journal 2026",
    )
    model.validated_firmware = [firmware]
    model.clinically_validated = True
    model.save()
    return model


def test_pairing_records_the_versions_and_their_history(client, setup):
    response = _post(
        client,
        PAIR,
        {"serial_number": "BAND-0001", "firmware": "2.4.1", "hardware_version": "rev C", "app_version": "1.8.0"},
        setup.mine,
    )
    assert response.status_code == 200, response.content
    device = response.json()["device"]
    assert (device["firmware"], device["hardware_version"], device["app_version"]) == ("2.4.1", "rev C", "1.8.0")
    assert device["versions_reported_at"] is not None
    event = DeviceEvent.objects.get(device=setup.device, event_type=DeviceEvent.TYPE_VERSION_CHANGED)
    assert event is not None
    assert event.detail["to"] == {"firmware": "2.4.1", "hardware_version": "rev C", "app_version": "1.8.0"}
    assert event.detail["from"] == {"firmware": "", "hardware_version": "", "app_version": ""}
    assert event.organization_id == setup.hospital.org.id


def test_a_status_ping_logs_a_change_once_and_keeps_what_it_does_not_send(client, setup):
    pair(client, setup)
    first = _post(client, STATUS, {"battery_pct": 80, "firmware": "2.4.1", "app_version": "1.8.0"}, setup.mine)
    assert first.status_code == 200, first.content
    _post(client, STATUS, {"battery_pct": 79, "firmware": "2.4.1"}, setup.mine)  # same: no new event
    upgraded = _post(client, STATUS, {"battery_pct": 78, "firmware": "2.5.0"}, setup.mine)
    assert upgraded.json()["device"]["app_version"] == "1.8.0"  # not sent, kept

    events = DeviceEvent.objects.filter(device=setup.device, event_type=DeviceEvent.TYPE_VERSION_CHANGED).order_by(
        "created_at"
    )
    assert [e.detail["to"] for e in events] == [{"firmware": "2.4.1", "app_version": "1.8.0"}, {"firmware": "2.5.0"}]
    last = events.last()
    assert last is not None and last.detail["from"] == {"firmware": "2.4.1"}

    staff = client.get(f"/api/devices/{setup.device.id}/", **setup.staff).json()
    assert staff["firmware"] == "2.5.0" and staff["app_version"] == "1.8.0"
    assert any(e["event_type"] == "version_changed" for e in staff["recent_events"])


@pytest.mark.parametrize(
    "bad",
    [{"firmware": "2.4.1<script>"}, {"firmware": "x" * 65}, {"hardware_version": "-rev"}, {"app_version": "1.0 ✓"}],
)
def test_versions_are_checked_like_every_other_input(client, setup, bad):
    pair(client, setup)
    response = _post(client, STATUS, {"battery_pct": 50, **bad}, setup.mine)
    assert response.status_code == 400
    assert set(bad) <= set(response.json())


def test_a_window_upload_names_the_firmware_on_every_reading(client, setup):
    pair(client, setup)
    body = {
        "device": {"firmware": "2.4.1", "hardware_version": "rev C", "app_version": "1.8.0"},
        "windows": [window(s) for s in starts(2)],
    }
    response = _post(client, WINDOWS, body, setup.mine)
    assert response.status_code == 201, response.content
    assert response.json()["firmware"] == "2.4.1"
    readings = VitalReading.objects.filter(device=setup.device)
    assert readings.count() == 2
    assert set(readings.values_list("device_firmware", flat=True)) == {"2.4.1"}
    setup.device.refresh_from_db()
    assert setup.device.hardware_version == "rev C"


@pytest.mark.parametrize(
    "body",
    [
        {"device": {"firmware": "2.4.1", "serial": "x"}},
        {"device": {"firmware": 241}},
        {"device": "2.4.1"},
        {"device": {"firmware": "bad version!"}},
        {"battery": 50},
    ],
)
def test_a_malformed_device_block_refuses_the_whole_batch(client, setup, body):
    pair(client, setup)
    response = _post(client, WINDOWS, {**body, "windows": [window(s) for s in starts(1)]}, setup.mine)
    assert response.status_code == 400, response.content
    assert not VitalReading.objects.filter(device=setup.device).exists()


def test_a_validated_model_on_unvalidated_firmware_stays_unverified(client, setup):
    Device.objects.filter(pk=setup.device.pk).update(model=_validated_model("2.4.1"))
    pair(client, setup)

    old = _post(
        client, WINDOWS, {"device": {"firmware": "2.3.0"}, "windows": [window(starts(2)[0])]}, setup.mine
    ).json()
    assert old["unverified_device"] is True and old["unverified_reason"] == "firmware_not_validated"
    mine = client.get(MINE, **setup.mine).json()
    assert "software version" in mine["warning"] and mine["device"]["unverified_reason"] == "firmware_not_validated"

    # 2.3.0 was last confirmed before the next window began (batch 62: a window
    # started before that confirmation was made by 2.3.0, not by the new one).
    Device.objects.filter(pk=setup.device.pk).update(versions_reported_at=timezone.now() - timedelta(minutes=20))
    new = _post(
        client, WINDOWS, {"device": {"firmware": "2.4.1"}, "windows": [window(starts(2)[1])]}, setup.mine
    ).json()
    assert new["unverified_device"] is False and new["unverified_reason"] is None
    flags = dict(VitalReading.objects.filter(device=setup.device).values_list("device_firmware", "unverified_device"))
    assert flags == {"2.3.0": True, "2.4.1": False}
    assert client.get(MINE, **setup.mine).json()["warning"] is None


def test_a_band_reporting_no_firmware_is_unverified_on_a_firmware_listed_model(client, setup):
    Device.objects.filter(pk=setup.device.pk).update(model=_validated_model("2.4.1"))
    pair(client, setup)
    body = _post(client, WINDOWS, {"windows": [window(starts(1)[0])]}, setup.mine).json()
    assert body["unverified_reason"] == "firmware_not_validated"


def test_a_pre_phase_15_validated_entry_still_vouches_for_any_firmware(client, setup):
    legacy = DeviceModel.objects.create(manufacturer="Acme", model_name="Legacy", clinically_validated=True)
    Device.objects.filter(pk=setup.device.pk).update(model=legacy)
    pair(client, setup)
    body = _post(client, WINDOWS, {"device": {"firmware": "9.9"}, "windows": [window(starts(1)[0])]}, setup.mine)
    assert body.json()["unverified_device"] is False


def test_the_reasons_for_an_unverified_band(setup):
    device = setup.device
    assert device.unverified_reason == Device.UNVERIFIED_NO_MODEL
    device.model = DeviceModel.objects.create(manufacturer="Acme", model_name="Plain")
    assert device.unverified_reason == Device.UNVERIFIED_MODEL_NOT_VALIDATED
    device.model = _validated_model("1.0")
    device.firmware = "1.0"
    assert device.unverified_reason is None and device.is_verified
    device.model.is_active = False
    assert device.unverified_reason == Device.UNVERIFIED_MODEL_RETIRED


def test_her_unpaired_band_cannot_report_versions(client, setup):
    response = _post(client, STATUS, {"battery_pct": 50, "firmware": "2.4.1"}, setup.mine)
    assert response.status_code == 404
    setup.device.refresh_from_db()
    assert setup.device.firmware == "" and setup.device.assigned_at < timezone.now() - timedelta(days=1)
