"""The hospital's band endpoints and the platform's band-model catalogue (Phase 5)."""

import json
import random
from datetime import timedelta

import pytest
from django.conf import settings
from django.core.management import call_command
from django.utils import timezone

from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.vitals import simulator
from momcare_platform.modules.pregnancy.vitals.ingestion import ingest_windows, parse_batch
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceEvent, DeviceModel, VitalReading
from momcare_platform.modules.pregnancy.vitals.services import assign_device

pytestmark = pytest.mark.django_db

PLATFORM = "/api/platform-admin/device-models/"


def make_patient(hospital, email=None):
    patient = onboard_patient(
        organization=hospital.org,
        patient_data={"first_name": "Ayesha", "last_name": "Bibi"},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=24)},
    )
    if email:
        user = User.objects.create_user(
            email=email,
            password="MotherPass!2026",
            first_name="Ayesha",
            last_name="Bibi",
            role=Role.objects.get(code=settings.ROLE_PATIENT),
        )
        user.organization = hospital.org
        user.is_email_verified = True
        user.save()
        patient.user = user
        patient.save(update_fields=["user", "updated_at"])
    return patient


@pytest.fixture
def platform_admin(db, auth):
    User.objects.create_user(
        email="platform@band.test",
        password="TestPass!2026",
        first_name="Platform",
        last_name="Admin",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
    )
    return auth("platform@band.test")


@pytest.fixture
def hospital(make_hospital, auth):
    h = make_hospital("Device Staff Hospital")
    h.headers = auth(h.admin.email)
    return h


def worn_device(hospital, *, paired=True, ago=timedelta(days=1)):
    patient = make_patient(hospital)
    device = Device.objects.create(organization=hospital.org, serial_number=f"W-{Device.objects.count() + 1:04d}")
    assign_device(device=device, pregnancy=patient.current_pregnancy)
    Device.objects.filter(pk=device.pk).update(
        assigned_at=timezone.now() - ago,
        paired_at=timezone.now() - ago if paired else None,
    )
    device.refresh_from_db()
    return device, patient


# -- device detail / update / status / coverage --------------------------------------


def test_get_device_shows_band_state_and_history(client, hospital):
    device, patient = worn_device(hospital)
    Device.objects.filter(pk=device.pk).update(battery_pct=64, firmware="2.0.1", last_seen_at=timezone.now())

    body = client.get(f"/api/devices/{device.id}/", **hospital.headers).json()

    assert body["serial_number"] == device.serial_number
    assert body["wearer_name"] == patient.full_name
    # The portal's "Open patient" link needs her Patient id, not the pregnancy's.
    assert body["wearer_patient_id"] == str(patient.id)
    assert body["battery_pct"] == 64 and body["firmware"] == "2.0.1"
    assert body["is_paired"] is True and body["is_verified"] is False
    assert body["recent_events"] == []


def test_another_hospitals_band_is_not_found(client, hospital, make_hospital, auth):
    other = make_hospital("Other Device Hospital")
    theirs = Device.objects.create(organization=other.org, serial_number="THEIRS-9")

    for method, path, data in (
        ("get", f"/api/devices/{theirs.id}/", None),
        ("patch", f"/api/devices/{theirs.id}/", {"notes": "x"}),
        ("post", f"/api/devices/{theirs.id}/status/", {"status": "lost"}),
        ("get", f"/api/devices/{theirs.id}/coverage/", None),
    ):
        kwargs = {"data": json.dumps(data), "content_type": "application/json"} if data else {}
        assert getattr(client, method)(path, **kwargs, **hospital.headers).status_code == 404
    theirs.refresh_from_db()
    assert theirs.status == Device.STATUS_IN_STOCK and theirs.notes == ""


def test_patients_cannot_use_the_staff_device_routes(client, hospital, auth):
    device, _ = worn_device(hospital)
    make_patient(hospital, email="mum@devicestaff.test")
    headers = auth("mum@devicestaff.test", "MotherPass!2026")
    assert client.get(f"/api/devices/{device.id}/", **headers).status_code == 403
    assert client.get("/api/device-models/", **headers).status_code == 403


def test_update_device_sets_model_notes_but_never_serial_or_status(client, hospital):
    device = Device.objects.create(organization=hospital.org, serial_number="UPD-1")
    model = DeviceModel.objects.create(manufacturer="Acme", model_name="Pulse 2", clinically_validated=True)

    response = client.patch(
        f"/api/devices/{device.id}/",
        data=json.dumps({"model": str(model.id), "notes": "Spare strap", "serial_number": "HACK", "status": "lost"}),
        content_type="application/json",
        **hospital.headers,
    )

    assert response.status_code == 200, response.content
    device.refresh_from_db()
    assert device.model_id == model.id and device.notes == "Spare strap"
    assert device.serial_number == "UPD-1" and device.status == Device.STATUS_IN_STOCK
    assert response.json()["is_verified"] is True

    retired = DeviceModel.objects.create(manufacturer="Acme", model_name="Old", is_active=False)
    response = client.patch(
        f"/api/devices/{device.id}/",
        data=json.dumps({"model": str(retired.id)}),
        content_type="application/json",
        **hospital.headers,
    )
    assert response.status_code == 400


def test_marking_a_worn_band_faulty_takes_it_off_her_and_ends_the_pairing(client, hospital):
    device, patient = worn_device(hospital)

    response = client.post(
        f"/api/devices/{device.id}/status/",
        data={"status": "faulty", "reason": "Strap sensor cracked"},
        content_type="application/json",
        **hospital.headers,
    )

    assert response.status_code == 200, response.content
    device.refresh_from_db()
    assert device.status == Device.STATUS_FAULTY
    assert device.assigned_pregnancy is None and device.paired_at is None
    event = DeviceEvent.objects.get(device=device, event_type=DeviceEvent.TYPE_STATUS_CHANGED)
    assert event.detail == {"from": "assigned", "to": "faulty", "reason": "Strap sensor cracked"}
    assert event.pregnancy_id == patient.current_pregnancy.id

    for status in ("lost", "in_stock"):
        assert (
            client.post(
                f"/api/devices/{device.id}/status/",
                data={"status": status},
                content_type="application/json",
                **hospital.headers,
            ).status_code
            == 200
        )
    device.refresh_from_db()
    assert device.status == Device.STATUS_IN_STOCK


def test_status_endpoint_never_assigns_and_never_shelves_a_worn_band(client, hospital):
    device, _ = worn_device(hospital)
    url = f"/api/devices/{device.id}/status/"
    assert (
        client.post(url, data={"status": "assigned"}, content_type="application/json", **hospital.headers).status_code
        == 400
    )
    assert (
        client.post(url, data={"status": "in_stock"}, content_type="application/json", **hospital.headers).status_code
        == 400
    )
    device.refresh_from_db()
    assert device.status == Device.STATUS_ASSIGNED


def test_coverage_counts_days_with_measured_windows(client, hospital):
    device, _ = worn_device(hospital, ago=timedelta(days=3))
    # Noon yesterday (twice) and noon two days ago, UTC (the location's zone):
    # clear of midnight whenever the test runs.
    today = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    rng = random.Random(1)
    starts = [
        today - timedelta(days=1) + timedelta(hours=12),
        today - timedelta(days=1) + timedelta(hours=12, minutes=5),
        today - timedelta(days=2) + timedelta(hours=12),
    ]
    ingest_windows(device, parse_batch({"windows": [simulator.make_window(s, rng=rng) for s in starts]}))
    empty = {"window_start": (today - timedelta(days=1) + timedelta(hours=6)).isoformat()}
    ingest_windows(device, parse_batch({"windows": [empty]}))

    body = client.get(f"/api/devices/{device.id}/coverage/?months=2", **hospital.headers).json()

    assert len(body["months"]) == 2
    total_days = sum(m["reading_days"] for m in body["months"])
    total_windows = sum(m["windows"] for m in body["months"])
    assert total_windows == 3  # the empty window is not coverage
    assert total_days == 2
    assert client.get(f"/api/devices/{device.id}/coverage/?months=99", **hospital.headers).status_code == 400


def test_registering_a_band_still_works_and_accepts_a_model(client, hospital):
    model = DeviceModel.objects.create(manufacturer="Acme", model_name="Pulse 2", clinically_validated=True)
    old = client.post(
        "/api/devices/", data={"serial_number": "REG-1"}, content_type="application/json", **hospital.headers
    )
    new = client.post(
        "/api/devices/",
        data={"serial_number": "REG-2", "model": str(model.id)},
        content_type="application/json",
        **hospital.headers,
    )
    assert old.status_code == 201 and old.json()["model"] is None
    assert new.status_code == 201 and new.json()["model_detail"]["model_name"] == "Pulse 2"


# -- the catalogue ---------------------------------------------------------------


def test_platform_admin_runs_the_catalogue(client, platform_admin):
    # Phase 15: "validated" is never typed in -- it needs linked evidence
    # (POST .../validations/), so the flag on create/update is refused.
    refused = client.post(
        PLATFORM,
        data={"manufacturer": "Acme Health", "model_name": "Pulse 2", "clinically_validated": True},
        content_type="application/json",
        **platform_admin,
    )
    assert refused.status_code == 400 and "clinically_validated" in refused.json()
    created = client.post(
        PLATFORM,
        data={
            "manufacturer": "Acme Health",
            "model_name": "Pulse 2",
            "vitals_supported": ["heart_rate", "spo2", "heart_rate"],
            "notes": "Validation study on file.",
        },
        content_type="application/json",
        **platform_admin,
    )
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["vitals_supported"] == ["heart_rate", "spo2"] and body["is_approved"] is False
    url = f"{PLATFORM}{body['id']}/"

    assert client.get(PLATFORM, **platform_admin).json()["count"] == 1
    assert client.get(url, **platform_admin).json()["device_count"] == 0
    patched = client.patch(
        url, data={"clinically_validated": False}, content_type="application/json", **platform_admin
    )
    assert patched.status_code == 400
    patched = client.patch(url, data={"notes": "Retail band."}, content_type="application/json", **platform_admin)
    assert patched.status_code == 200 and patched.json()["is_approved"] is False
    duplicate = client.post(
        PLATFORM,
        data={"manufacturer": "acme health", "model_name": "PULSE 2"},
        content_type="application/json",
        **platform_admin,
    )
    assert duplicate.status_code == 400
    bad = client.post(
        PLATFORM,
        data={"manufacturer": "Acme", "model_name": "X", "vitals_supported": ["glucose"]},
        content_type="application/json",
        **platform_admin,
    )
    assert bad.status_code == 400

    assert client.delete(url, **platform_admin).status_code == 204
    assert client.get(url, **platform_admin).status_code == 404


def test_a_model_in_use_cannot_be_deleted_only_retired(client, platform_admin, make_hospital):
    hospital = make_hospital("Catalogue Hospital")
    model = DeviceModel.objects.create(manufacturer="Acme", model_name="Pulse 2")
    Device.objects.create(organization=hospital.org, serial_number="M-1", model=model)

    assert client.delete(f"{PLATFORM}{model.id}/", **platform_admin).status_code == 409
    assert (
        client.patch(
            f"{PLATFORM}{model.id}/", data={"is_active": False}, content_type="application/json", **platform_admin
        ).json()["is_active"]
        is False
    )


def test_hospital_staff_read_the_active_catalogue_but_cannot_edit_it(client, hospital):
    DeviceModel.objects.create(manufacturer="Acme", model_name="Pulse 2", clinically_validated=True)
    DeviceModel.objects.create(manufacturer="Acme", model_name="Retired", is_active=False)

    body = client.get("/api/device-models/", **hospital.headers).json()
    assert [m["model_name"] for m in body["results"]] == ["Pulse 2"]
    assert "device_count" not in body["results"][0]
    assert client.get(PLATFORM, **hospital.headers).status_code == 403
    assert (
        client.post(
            PLATFORM,
            data={"manufacturer": "A", "model_name": "B"},
            content_type="application/json",
            **hospital.headers,
        ).status_code
        == 403
    )


# -- the scheduled check and the simulator command ----------------------------------


def test_beat_schedules_the_offline_check():
    schedule = {entry["task"]: entry["schedule"] for entry in settings.CELERY_BEAT_SCHEDULE.values()}
    assert schedule["monitoring.check_device_offline"] == 15 * 60.0
    from config.celery_app import app  # noqa: PLC0415

    app.loader.import_default_modules()
    assert "monitoring.check_device_offline" in app.tasks


def test_the_offline_command_and_task_cross_every_hospital(hospital, make_hospital):
    other = make_hospital("Second Device Hospital")
    worn_device(hospital, ago=timedelta(hours=6))
    worn_device(other, ago=timedelta(hours=6))
    worn_device(other, paired=False, ago=timedelta(hours=6))  # never paired: nothing expected yet

    call_command("check_device_offline")
    from momcare_platform.modules.pregnancy.vitals.tasks import check_device_offline_task  # noqa: PLC0415

    assert check_device_offline_task() == 0
    assert DeviceEvent.objects.filter(event_type=DeviceEvent.TYPE_OFFLINE).count() == 2


def test_simulate_band_refuses_without_debug(hospital):
    make_patient(hospital, email="sim@devicestaff.test")
    with pytest.raises(Exception, match="DEBUG"):
        call_command("simulate_band", email="sim@devicestaff.test")


def test_simulate_band_streams_a_scenario_through_ingestion(hospital, settings):
    settings.DEBUG = True
    patient = make_patient(hospital, email="sim2@devicestaff.test")

    call_command("simulate_band", email="sim2@devicestaff.test", scenario="gradual_hypertension", windows=24)

    device = Device.objects.get(assigned_pregnancy=patient.current_pregnancy)
    assert device.is_paired
    assert VitalReading.objects.filter(device=device, source=VitalReading.SOURCE_DEVICE).count() == 24
    assert Alert.objects.get(pregnancy=patient.current_pregnancy, status__in=Alert.LIVE_STATUSES).level == "high"

    # Re-running the same scenario stores nothing twice.
    call_command("simulate_band", email="sim2@devicestaff.test", scenario="gradual_hypertension", windows=24)
    assert VitalReading.objects.filter(device=device).count() <= 25


def test_a_bands_history_shows_only_this_hospitals_rows(client, hospital, make_hospital):
    """An NGO band lent on to this hospital still carries the previous
    hospital's events (the pairing names her). The view filtered nothing and
    relied on RLS alone (12 Dec 2026)."""
    device, _ = worn_device(hospital)
    elsewhere = make_hospital("Previous Lender Hospital")
    DeviceEvent.objects.create(organization=elsewhere.org, device=device, event_type=DeviceEvent.TYPE_STATUS_CHANGED)
    DeviceEvent.objects.create(organization=hospital.org, device=device, event_type=DeviceEvent.TYPE_STATUS_CHANGED)

    events = client.get(f"/api/devices/{device.id}/", **hospital.headers).json()["recent_events"]

    assert len(events) == 1, events


def test_a_band_is_registered_in_stock_whatever_status_is_sent(client, hospital):
    """status was writable on create: "assigned" with no wearer left a band
    nobody could pair, with no DeviceEvent (12 Dec 2026)."""
    response = client.post(
        "/api/devices/",
        data=json.dumps({"serial_number": "ODD-0001", "status": "assigned"}),
        content_type="application/json",
        **hospital.headers,
    )
    assert response.status_code == 201, response.content
    assert Device.objects.get(serial_number="ODD-0001").status == Device.STATUS_IN_STOCK


def test_the_device_list_names_her_patient_record(client, hospital):
    device, patient = worn_device(hospital)

    rows = client.get("/api/devices/", **hospital.headers).json()["results"]

    row = next(r for r in rows if r["id"] == str(device.id))
    assert row["wearer_patient_id"] == str(patient.id)
    assert row["wearer_patient_id"] != row["assigned_pregnancy"]
