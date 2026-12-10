"""Vital readings, device assignment, and the tenant boundary around both.

Readings are the most sensitive data in the system — a continuous record of a
woman's body — so the isolation tests here matter at least as much as the ones
guarding patient records.
"""

import json
from datetime import timedelta

import pytest
from django.conf import settings
from django.utils import timezone

from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.modules.pregnancy.vitals.models import Device, VitalReading
from momcare_platform.modules.pregnancy.vitals.services import (
    MonitoringError,
    assign_device,
    latest_readings,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def pregnancy_for(db):
    """Enrol a patient with an active pregnancy at a given hospital."""

    def _make(hospital, *, first_name="Ayesha", weeks_pregnant=28):
        lmp = timezone.now().date() - timedelta(weeks=weeks_pregnant)
        patient = onboard_patient(
            organization=hospital.org,
            patient_data={"first_name": first_name, "last_name": "Bibi"},
            pregnancy_data={"lmp": lmp},
        )
        return patient.current_pregnancy

    return _make


@pytest.fixture
def device_for(db):
    def _make(hospital, serial="MC-0001"):
        return Device.objects.create(organization=hospital.org, serial_number=serial)

    return _make


def readings_url(pregnancy_id):
    return f"/api/pregnancies/{pregnancy_id}/readings/"


# ── Recording readings ───────────────────────────────────────────────────────


def test_staff_can_record_a_blood_pressure_by_hand(client, make_hospital, pregnancy_for, auth):
    """A nurse with a cuff must be able to use the system before any band exists."""
    hospital = make_hospital("Manual Hospital")
    pregnancy = pregnancy_for(hospital)

    response = client.post(
        readings_url(pregnancy.id),
        data=json.dumps({"source": "manual", "systolic_bp": "128.0", "diastolic_bp": "82.0"}),
        content_type="application/json",
        **auth(hospital.admin.email),
    )

    assert response.status_code == 201
    body = response.json()
    assert body["systolic_bp"] == "128.00"
    assert body["diastolic_bp"] == "82.00"
    assert body["source"] == VitalReading.SOURCE_MANUAL

    reading = VitalReading.objects.get(id=body["id"])
    assert reading.recorded_by == hospital.admin


def test_blood_pressure_needs_both_numbers(client, make_hospital, pregnancy_for, auth):
    """A systolic with no diastolic is not a blood pressure, and a rule
    evaluating 140/? could not decide anything."""
    hospital = make_hospital("Half BP Hospital")
    pregnancy = pregnancy_for(hospital)

    response = client.post(
        readings_url(pregnancy.id),
        data=json.dumps({"source": "manual", "systolic_bp": "140.0"}),
        content_type="application/json",
        **auth(hospital.admin.email),
    )

    assert response.status_code == 400
    assert "diastolic_bp" in response.json()


def test_systolic_must_exceed_diastolic(client, make_hospital, pregnancy_for, auth):
    hospital = make_hospital("Inverted BP Hospital")
    pregnancy = pregnancy_for(hospital)

    response = client.post(
        readings_url(pregnancy.id),
        data=json.dumps({"source": "manual", "systolic_bp": "80.0", "diastolic_bp": "120.0"}),
        content_type="application/json",
        **auth(hospital.admin.email),
    )

    assert response.status_code == 400


def test_source_is_required(client, make_hospital, pregnancy_for, auth):
    """A device being assigned never implies these particular numbers came
    from it — every write has to say where it came from, explicitly."""
    hospital = make_hospital("No Source Hospital")
    pregnancy = pregnancy_for(hospital)

    response = client.post(
        readings_url(pregnancy.id),
        data=json.dumps({"heart_rate": "88"}),
        content_type="application/json",
        **auth(hospital.admin.email),
    )

    assert response.status_code == 400
    assert "source" in response.json()


def test_readings_are_refused_on_a_pregnancy_that_has_ended(
    client,
    make_hospital,
    pregnancy_for,
    auth,
):
    """A delivered pregnancy is closed history; new observations do not belong."""
    hospital = make_hospital("Ended Hospital")
    pregnancy = pregnancy_for(hospital)
    pregnancy.status = Pregnancy.STATUS_DELIVERED
    pregnancy.save(update_fields=["status", "updated_at"])

    response = client.post(
        readings_url(pregnancy.id),
        data=json.dumps({"source": "manual", "heart_rate": "88"}),
        content_type="application/json",
        **auth(hospital.admin.email),
    )

    assert response.status_code == 400


# ── Latest reading ───────────────────────────────────────────────────────────


def test_latest_returns_the_most_recently_recorded_reading(make_hospital, pregnancy_for):
    """One reading event carries every vital together (wide format) — there is
    exactly one 'latest', not one per vital type."""
    hospital = make_hospital("Latest Hospital")
    pregnancy = pregnancy_for(hospital)
    now = timezone.now()

    VitalReading.objects.create(
        pregnancy=pregnancy,
        source=VitalReading.SOURCE_MANUAL,
        heart_rate=80,
        recorded_at=now - timedelta(hours=2),
    )
    newest = VitalReading.objects.create(
        pregnancy=pregnancy,
        source=VitalReading.SOURCE_MANUAL,
        heart_rate=95,
        recorded_at=now,
    )

    latest = latest_readings(pregnancy)
    assert latest is not None
    assert latest.id == newest.id


def test_two_readings_stamped_the_same_moment_the_one_saved_last_is_latest(client, make_hospital, pregnancy_for, auth):
    """Two lab reports collected the same day are both stamped 09:00 that day. Seen live on
    10 Dec 2026: her summary and the portal's snapshot called the OLDER report's values her
    latest, because the tie fell to Postgres (or, in lists, to the random UUID). The newest
    in clinical time, then the one saved last (``core.common.ordering.NEWEST_FIRST``)."""
    import uuid  # noqa: PLC0415

    from momcare_platform.core.ai.services import _build_data_snapshot  # noqa: PLC0415

    hospital = make_hospital("Tie Hospital")
    pregnancy = pregnancy_for(hospital)
    moment = timezone.now() - timedelta(hours=3)
    # UUIDs chosen so the old tie-break (ascending id) would put the earlier report first.
    VitalReading.objects.create(
        id=uuid.UUID("00000000-0000-4000-8000-000000000001"),
        pregnancy=pregnancy,
        source=VitalReading.SOURCE_LAB_REPORT,
        blood_glucose=92,
        hemoglobin=10.6,
        recorded_at=moment,
    )
    newer = VitalReading.objects.create(
        id=uuid.UUID("ffffffff-ffff-4fff-bfff-ffffffffffff"),
        pregnancy=pregnancy,
        source=VitalReading.SOURCE_LAB_REPORT,
        blood_glucose=104,
        hemoglobin=11.2,
        recorded_at=moment,
    )

    latest = latest_readings(pregnancy)
    assert latest is not None
    assert latest.id == newer.id

    response = client.get(readings_url(pregnancy.id), **auth(hospital.admin.email))
    assert response.status_code == 200
    first = response.json()["results"][0]
    assert first["id"] == str(newer.id)

    snapshot = _build_data_snapshot(pregnancy.patient)
    assert snapshot["latest_readings"]["blood_glucose"] == 104
    assert float(snapshot["latest_readings"]["hemoglobin"]) == 11.2


def test_no_readings_yet_is_absent_not_a_fabricated_normal_value(client, make_hospital, pregnancy_for, auth):
    """Missing data must stay visibly missing. A screen that looks calm because
    readings stopped arriving is the worst failure this system could have."""
    hospital = make_hospital("Absent Hospital")
    pregnancy = pregnancy_for(hospital)

    assert latest_readings(pregnancy) is None

    body = client.get(
        f"/api/pregnancies/{pregnancy.id}/readings/latest/",
        **auth(hospital.admin.email),
    ).json()
    assert body["reading"] is None
    assert body["total_count"] == 0


# ── Devices ──────────────────────────────────────────────────────────────────


def test_assigning_a_device_links_readings_to_the_wearer(make_hospital, pregnancy_for, device_for):
    hospital = make_hospital("Wearer Hospital")
    pregnancy = pregnancy_for(hospital)
    device = device_for(hospital)

    assign_device(device=device, pregnancy=pregnancy, acquisition=Device.ACQUISITION_LOANED)

    device.refresh_from_db()
    assert device.status == Device.STATUS_ASSIGNED
    assert device.assigned_pregnancy == pregnancy
    assert device.is_assigned


def test_a_device_cannot_be_worn_by_two_patients(make_hospital, pregnancy_for, device_for):
    hospital = make_hospital("Two Wrists Hospital")
    first = pregnancy_for(hospital, first_name="First")
    second = pregnancy_for(hospital, first_name="Second")
    device = device_for(hospital)
    assign_device(device=device, pregnancy=first)

    with pytest.raises(MonitoringError, match="already assigned"):
        assign_device(device=device, pregnancy=second)


def test_a_patient_cannot_wear_two_devices(make_hospital, pregnancy_for, device_for):
    hospital = make_hospital("Two Bands Hospital")
    pregnancy = pregnancy_for(hospital)
    assign_device(device=device_for(hospital, "MC-A"), pregnancy=pregnancy)

    with pytest.raises(MonitoringError, match="already wearing"):
        assign_device(device=device_for(hospital, "MC-B"), pregnancy=pregnancy)


def test_a_device_from_another_hospital_is_refused(make_hospital, pregnancy_for, device_for):
    """Otherwise one hospital's device would file readings against another's patient."""
    alpha = make_hospital("Alpha Devices")
    beta = make_hospital("Beta Devices")
    pregnancy = pregnancy_for(alpha)
    beta_device = device_for(beta, "MC-BETA")

    with pytest.raises(MonitoringError, match="different hospital"):
        assign_device(device=beta_device, pregnancy=pregnancy)


def test_unassigning_keeps_the_readings_already_collected(
    client,
    make_hospital,
    pregnancy_for,
    device_for,
    auth,
):
    """Readings are observations of things that happened; returning the band
    does not unmake them."""
    hospital = make_hospital("Return Hospital")
    pregnancy = pregnancy_for(hospital)
    device = device_for(hospital)
    assign_device(device=device, pregnancy=pregnancy)
    VitalReading.objects.create(
        pregnancy=pregnancy,
        recorded_at=timezone.now(),
        source=VitalReading.SOURCE_DEVICE,
        device=device,
        heart_rate=80,
    )
    before = pregnancy.readings.count()

    response = client.delete(
        f"/api/pregnancies/{pregnancy.id}/device/",
        **auth(hospital.admin.email),
    )

    assert response.status_code == 200
    assert pregnancy.readings.count() == before


# ── Tenant isolation ─────────────────────────────────────────────────────────


def test_readings_are_not_visible_across_hospitals(
    client,
    make_hospital,
    pregnancy_for,
    auth,
):
    alpha = make_hospital("Alpha Readings")
    beta = make_hospital("Beta Readings")
    beta_pregnancy = pregnancy_for(beta)
    VitalReading.objects.create(
        pregnancy=beta_pregnancy,
        recorded_at=timezone.now(),
        source=VitalReading.SOURCE_MANUAL,
        heart_rate=80,
    )

    response = client.get(readings_url(beta_pregnancy.id), **auth(alpha.admin.email))

    assert response.status_code == 404
    assert response.json()["detail"] == "Pregnancy not found."


def test_a_reading_cannot_be_filed_against_another_hospitals_patient(
    client,
    make_hospital,
    pregnancy_for,
    auth,
):
    alpha = make_hospital("Alpha Filing")
    beta = make_hospital("Beta Filing")
    beta_pregnancy = pregnancy_for(beta)

    response = client.post(
        readings_url(beta_pregnancy.id),
        data=json.dumps({"source": "manual", "heart_rate": "88"}),
        content_type="application/json",
        **auth(alpha.admin.email),
    )

    assert response.status_code == 404
    assert beta_pregnancy.readings.count() == 0


def test_device_list_never_crosses_hospitals(client, make_hospital, device_for, auth):
    alpha = make_hospital("Alpha Stock")
    beta = make_hospital("Beta Stock")
    device_for(alpha, "MC-ALPHA")
    device_for(beta, "MC-BETA")

    serials = {d["serial_number"] for d in client.get("/api/devices/", **auth(alpha.admin.email)).json()["results"]}

    assert serials == {"MC-ALPHA"}


def test_the_device_list_uses_the_standard_pagination_envelope(client, make_hospital, device_for, auth):
    """Used to return a bare array -- proves it now matches every other
    list endpoint's {count, page, page_size, total_pages, next, previous,
    results} shape."""
    hospital = make_hospital("Device Envelope Hospital")
    device_for(hospital, "MC-ENVELOPE")

    body = client.get("/api/devices/", **auth(hospital.admin.email)).json()

    assert set(body.keys()) == {"count", "page", "page_size", "total_pages", "next", "previous", "results"}
    assert body["count"] == 1


def test_clinical_staff_can_record_readings(client, make_hospital, make_staff, pregnancy_for, auth):
    """Nurses take the measurements — recording one is not an admin task."""
    hospital = make_hospital("Nurse Reading Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@reading.test")
    pregnancy = pregnancy_for(hospital)

    response = client.post(
        readings_url(pregnancy.id),
        data=json.dumps({"source": "manual", "body_temp_f": "99.1"}),
        content_type="application/json",
        **auth(nurse.email),
    )

    assert response.status_code == 201
