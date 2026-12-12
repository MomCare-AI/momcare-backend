"""The crew rota and training / certification records (Phase 22, design N7)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.conf import settings
from django.db import connection
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import CLINICAL_KEYS, PASSWORD, keys_in
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.bands import services as band_services
from momcare_platform.modules.pregnancy.bands.models import NgoTask
from momcare_platform.modules.pregnancy.emergencies.models import CrewMember, CrewShift, TrainingRecord
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import count_as, login, post, probe_role

pytestmark = pytest.mark.django_db

SHIFTS = "/api/ngo/crew-shifts/"
RECORDS = "/api/ngo/training-records/"


@pytest.fixture
def driver(world):
    return CrewMember.objects.create(
        ngo=world.one.ngo, ambulance=world.ambulance, name="Imran Driver", role="driver", phone="03001112233"
    )


def _shift(driver, ambulance, start, hours=8, **extra) -> dict:
    return {
        "crew_member": str(driver.pk),
        "ambulance": str(ambulance.pk) if ambulance else None,
        "starts_at": start.isoformat(),
        "ends_at": (start + timedelta(hours=hours)).isoformat(),
        **extra,
    }


def test_a_shift_and_the_days_rota(client, world, driver):
    headers = world.coordinator_auth()
    start = timezone.now() - timedelta(hours=1)
    created = post(client, SHIFTS, headers, _shift(driver, world.ambulance, start))
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["role"] == "driver" and body["on_duty_now"] is True
    assert body["ambulance"]["registration_number"] == "LEA-1234"

    rota_day = client.get("/api/ngo/rota/", **headers).json()
    vehicle = rota_day["ambulances"][0]
    assert vehicle["on_duty_now"] == ["Imran Driver"] and vehicle["uncovered_now"] is False
    # The rota never changes the ambulance's own status.
    assert vehicle["ambulance"]["status"] == "available"
    listed = client.get(SHIFTS, **headers).json()
    assert listed["count"] == 1 and keys_in(listed) & CLINICAL_KEYS == set()


def test_one_person_is_never_on_two_overlapping_shifts(client, world, driver):
    headers = world.ngo_one()
    start = timezone.now() + timedelta(days=1)
    assert post(client, SHIFTS, headers, _shift(driver, world.ambulance, start)).status_code == 201
    clash = post(client, SHIFTS, headers, _shift(driver, None, start + timedelta(hours=7), hours=4))
    assert clash.status_code == 409 and clash.json()["code"] == "shift_overlap"
    assert clash.json()["clashing_shift_id"]
    # Both times name their zone: the rota beside this message is drawn in the
    # reader's local time, and an unlabelled UTC time looked five hours wrong.
    assert clash.json()["detail"].count("UTC") == 2, clash.json()
    # Back to back is fine; another person at the same time is fine.
    assert post(client, SHIFTS, headers, _shift(driver, None, start + timedelta(hours=8))).status_code == 201
    medic = CrewMember.objects.create(ngo=world.one.ngo, name="Sana Medic", role="paramedic", phone="03002223344")
    assert post(client, SHIFTS, headers, _shift(medic, world.ambulance, start)).status_code == 201
    # An edit that would overlap is refused too.
    later = CrewShift.objects.get(crew_member=driver, starts_at=start + timedelta(hours=8))
    moved = client.patch(
        f"{SHIFTS}{later.pk}/",
        {"starts_at": (start + timedelta(hours=2)).isoformat()},
        content_type="application/json",
        **headers,
    )
    assert moved.status_code == 409
    # A cancelled shift frees the time.
    first = CrewShift.objects.get(crew_member=driver, starts_at=start)
    assert post(client, f"{SHIFTS}{first.pk}/cancel/", headers, {"reason": "Sick"}).status_code == 200
    assert post(client, SHIFTS, headers, _shift(driver, None, start + timedelta(hours=1), hours=2)).status_code == 201


def test_shift_rules(client, world, driver):
    headers = world.ngo_one()
    start = timezone.now() + timedelta(days=1)
    too_long = post(client, SHIFTS, headers, _shift(driver, None, start, hours=30))
    assert too_long.status_code == 400 and too_long.json()["code"] == "too_long"
    backwards = post(client, SHIFTS, headers, _shift(driver, None, start, hours=-2))
    assert backwards.status_code == 400
    # Another NGO's crew member or ambulance is simply not found.
    other = CrewMember.objects.create(ngo=world.two.ngo, name="Other Crew", phone="03003334455")
    assert post(client, SHIFTS, headers, _shift(other, None, start)).status_code == 400
    assert post(client, SHIFTS, headers, _shift(driver, world.other_ambulance, start)).status_code == 400
    shift_id = post(client, SHIFTS, headers, _shift(driver, None, start)).json()["id"]
    assert client.get(f"{SHIFTS}{shift_id}/", **world.ngo_two()).status_code == 404
    # An ended shift is part of the record.
    CrewShift.objects.filter(pk=shift_id).update(
        starts_at=timezone.now() - timedelta(hours=10), ends_at=timezone.now() - timedelta(hours=2)
    )
    edited = client.patch(f"{SHIFTS}{shift_id}/", {"note": "x"}, content_type="application/json", **headers)
    assert edited.status_code == 409 and edited.json()["code"] == "ended"


# ── Training records ────────────────────────────────────────────────────────


def _record(holder: dict, *, expires_in_days: int | None, **extra) -> dict:
    today = timezone.localdate()
    return {
        **holder,
        "course": "Basic Life Support",
        "provider": "Rescue 1122 Academy",
        "certificate_number": "BLS-2026-0042",
        "completed_on": (today - timedelta(days=300)).isoformat(),
        "expires_on": (today + timedelta(days=expires_in_days)).isoformat() if expires_in_days is not None else None,
        **extra,
    }


def test_training_records_their_status_and_the_expiring_list(client, world, driver):
    headers = world.coordinator_auth()
    soon = post(client, RECORDS, headers, _record({"crew_member": str(driver.pk)}, expires_in_days=10))
    assert soon.status_code == 201, soon.content
    assert soon.json()["status"] == "expiring" and soon.json()["holder"]["name"] == "Imran Driver"
    fine = post(client, RECORDS, headers, _record({"user": str(world.coordinator.pk)}, expires_in_days=200))
    assert fine.json()["status"] == "valid"
    gone = post(client, RECORDS, headers, _record({"crew_member": str(driver.pk)}, expires_in_days=-5))
    assert gone.json()["status"] == "expired"
    forever = post(client, RECORDS, headers, _record({"crew_member": str(driver.pk)}, expires_in_days=None))
    assert forever.json()["status"] == "no_expiry"

    expiring = client.get(f"{RECORDS}expiring/", **headers).json()
    assert [r["status"] for r in expiring["results"]] == ["expired", "expiring"]
    assert client.get(f"{RECORDS}expiring/?days=365", **headers).json()["count"] == 3
    assert client.get(f"{RECORDS}?status=valid", **headers).json()["count"] == 1
    assert keys_in(expiring) & CLINICAL_KEYS == set()


def test_a_record_needs_one_holder_of_the_ngo_and_sane_dates(client, world, driver):
    headers = world.ngo_one()
    both = post(
        client,
        RECORDS,
        headers,
        _record({"crew_member": str(driver.pk), "user": str(world.coordinator.pk)}, expires_in_days=10),
    )
    assert both.status_code == 400
    far_account = world.two.admin
    assert (
        post(client, RECORDS, headers, _record({"user": str(far_account.pk)}, expires_in_days=10)).status_code == 400
    )
    future = _record(
        {"crew_member": str(driver.pk)},
        expires_in_days=10,
        completed_on=(timezone.localdate() + timedelta(days=3)).isoformat(),
    )
    assert post(client, RECORDS, headers, future).status_code == 400
    backwards = _record({"crew_member": str(driver.pk)}, expires_in_days=-400)
    assert post(client, RECORDS, headers, backwards).json()["code"] == "invalid_dates"


def test_someone_other_than_the_holder_verifies_and_a_change_clears_it(client, world):
    record_id = post(
        client, RECORDS, world.ngo_one(), _record({"user": str(world.coordinator.pk)}, expires_in_days=90)
    ).json()["id"]
    own = post(client, f"{RECORDS}{record_id}/verify/", world.coordinator_auth())
    assert own.status_code == 403 and own.json()["code"] == "own_record"
    verified = post(client, f"{RECORDS}{record_id}/verify/", world.ngo_one())
    assert verified.status_code == 200 and verified.json()["verified"] is True
    renewed = client.patch(
        f"{RECORDS}{record_id}/",
        {"expires_on": (timezone.localdate() + timedelta(days=700)).isoformat()},
        content_type="application/json",
        **world.ngo_one(),
    )
    assert renewed.status_code == 200 and renewed.json()["verified"] is False
    assert client.get(f"{RECORDS}{record_id}/", **world.ngo_two()).status_code == 404


def test_the_sweep_opens_and_closes_certificate_tasks(client, world, driver):
    record_id = post(
        client, RECORDS, world.ngo_one(), _record({"crew_member": str(driver.pk)}, expires_in_days=12)
    ).json()["id"]
    first = band_services.generate_tasks()
    assert first[NgoTask.TYPE_CERTIFICATION_EXPIRING] == 1
    assert band_services.generate_tasks()[NgoTask.TYPE_CERTIFICATION_EXPIRING] == 0  # one open task
    task = NgoTask.objects.get(training_record_id=record_id)
    assert task.status == "open" and "Basic Life Support" in task.title and task.device_id is None
    listed = client.get("/api/ngo/tasks/?type=certification_expiring", **world.ngo_one()).json()
    assert listed["results"][0]["subject"] == "training_record"
    assert listed["results"][0]["training_record"]["holder"] == "Imran Driver"
    told = Notification.objects.filter(notification_type="certification_expiring")
    assert told.exists() and {n.ngo_id for n in told} == {world.one.ngo.pk}
    # Renewed: the next sweep closes the task.
    TrainingRecord.objects.filter(pk=record_id).update(expires_on=timezone.localdate() + timedelta(days=400))
    assert band_services.generate_tasks()["closed_renewed"] == 1
    task.refresh_from_db()
    assert task.status == "done" and task.resolution_note == "Certificate renewed"


def test_withdrawing_a_record_cancels_its_task(client, world, driver):
    record_id = post(
        client, RECORDS, world.ngo_one(), _record({"crew_member": str(driver.pk)}, expires_in_days=3)
    ).json()["id"]
    band_services.generate_tasks()
    no_reason = post(client, f"{RECORDS}{record_id}/withdraw/", world.ngo_one())
    assert no_reason.status_code == 400
    withdrawn = post(client, f"{RECORDS}{record_id}/withdraw/", world.ngo_one(), {"reason": "Entered twice"})
    assert withdrawn.status_code == 200 and withdrawn.json()["is_active"] is False
    assert NgoTask.objects.get(training_record_id=record_id).status == "cancelled"


def test_a_field_worker_reaches_neither_rota_nor_training(client, world):
    worker = User.objects.create_user(
        email="worker@edhi.test",
        password=PASSWORD,
        role=Role.objects.get(code=settings.ROLE_NGO_FIELD_WORKER),
        ngo=world.one.ngo,
    )
    headers = login(client, worker.email)
    for url in (SHIFTS, "/api/ngo/rota/", RECORDS, f"{RECORDS}expiring/"):
        assert client.get(url, **headers).status_code == 403
    assert client.get(SHIFTS, **world.hospital_admin()).status_code == 403


def test_rls_rota_and_training_are_their_ngos_only(world, driver):
    CrewShift.objects.create(
        ngo=world.one.ngo,
        crew_member=driver,
        role="driver",
        starts_at=timezone.now(),
        ends_at=timezone.now() + timedelta(hours=2),
    )
    TrainingRecord.objects.create(
        ngo=world.one.ngo, crew_member=driver, course="BLS", completed_on=timezone.localdate()
    )
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        for table in ("emergencies_crewshift", "emergencies_trainingrecord"):
            seen = (
                count_as(cursor, role, table, ngo=world.one.ngo.pk),
                count_as(cursor, role, table, ngo=world.two.ngo.pk),
                count_as(cursor, role, table, org=world.hospital.org.pk),
                count_as(cursor, role, table),
            )
            assert seen == (1, 0, 0, 0), table


def test_list_query_counts_are_fixed(client, world, driver, django_assert_max_num_queries):
    headers = world.ngo_one()
    for day in range(6):
        start = timezone.now() + timedelta(days=day, hours=1)
        post(client, SHIFTS, headers, _shift(driver, world.ambulance, start, hours=2))
        post(client, RECORDS, headers, _record({"crew_member": str(driver.pk)}, expires_in_days=day + 1))

    def count(url):
        from django.db import connection as conn  # noqa: PLC0415
        from django.test.utils import CaptureQueriesContext  # noqa: PLC0415

        with CaptureQueriesContext(conn) as captured:
            assert client.get(url, **headers).status_code == 200
        return len(captured)

    shifts_six = count(SHIFTS + "?to=" + (timezone.localdate() + timedelta(days=10)).isoformat())
    records_six = count(RECORDS)
    rota_day = count("/api/ngo/rota/")
    for day in range(6, 12):
        start = timezone.now() + timedelta(days=day, hours=1)
        post(client, SHIFTS, headers, _shift(driver, world.ambulance, start, hours=2))
        post(client, RECORDS, headers, _record({"crew_member": str(driver.pk)}, expires_in_days=day + 1))
    assert count(SHIFTS + "?to=" + (timezone.localdate() + timedelta(days=14)).isoformat()) == shifts_six
    assert count(RECORDS) == records_six
    assert count("/api/ngo/rota/") == rota_day


def test_impossible_dates_are_a_400_not_a_500(client, world):
    headers = world.ngo_one()
    assert client.get(f"{SHIFTS}?from=2026-13-01", **headers).status_code == 400
    assert client.get(f"{SHIFTS}?from=9999-12-31", **headers).status_code == 400  # overflowed: a 500
    assert client.get("/api/ngo/rota/?date=2026-02-30", **headers).status_code == 400
    assert client.get("/api/ngo/rota/?date=yesterday", **headers).status_code == 400


def test_a_shift_dated_year_one_is_a_400(client, world, driver):
    """Year 1 in Karachi is year 0 in UTC. Checked 12 Dec 2026: DRF already
    refuses it (no BC timestamp is stored); this keeps it so."""
    body = {
        "crew_member": str(driver.pk),
        "starts_at": "0001-01-01T03:00:00+05:00",
        "ends_at": "0001-01-01T04:00:00+05:00",
    }
    response = post(client, SHIFTS, world.ngo_one(), body)
    assert response.status_code == 400, response.content


def test_a_shift_in_year_9999_is_a_400(client, world, driver):
    """A second overlapping shift built its refusal from the first one's local
    time: 9999-12-31 overflowed it, a 500 instead of a 409."""
    body = {
        "crew_member": str(driver.pk),
        "starts_at": "9999-12-31T00:00:00Z",
        "ends_at": "9999-12-31T23:30:00Z",
    }
    response = post(client, SHIFTS, world.ngo_one(), body)
    assert response.status_code == 400, response.content
