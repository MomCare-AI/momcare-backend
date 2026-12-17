"""Review batch 52: the NGO rota after a person or an ambulance leaves."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.bands import services as band_services
from momcare_platform.modules.pregnancy.bands.models import NgoTask
from momcare_platform.modules.pregnancy.emergencies.models import CrewMember, CrewShift, TrainingRecord
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import post, world  # noqa: F401

pytestmark = pytest.mark.django_db
SHIFTS = "/api/ngo/crew-shifts/"


@pytest.fixture
def driver(world):
    return CrewMember.objects.create(
        ngo=world.one.ngo, ambulance=world.ambulance, name="Imran Driver", role="driver", phone="03001112233"
    )


def _shift(driver, ambulance, start, hours=8):
    return {
        "crew_member": str(driver.pk),
        "ambulance": str(ambulance.pk) if ambulance else None,
        "starts_at": start.isoformat(),
        "ends_at": (start + timedelta(hours=hours)).isoformat(),
    }


def test_a_deactivated_crew_member_is_taken_off_the_rota(client, world, driver):
    h = world.ngo_one()
    running = post(client, SHIFTS, h, _shift(driver, world.ambulance, timezone.now() - timedelta(hours=1)))
    later = post(client, SHIFTS, h, _shift(driver, world.ambulance, timezone.now() + timedelta(days=1)))
    assert running.status_code == 201 and later.status_code == 201
    assert post(client, f"/api/ngo/crew/{driver.pk}/deactivate/", h, {"reason": "Left the NGO"}).status_code == 200

    vehicle = client.get("/api/ngo/rota/", **h).json()["ambulances"][0]
    assert vehicle["on_duty_now"] == [] and vehicle["uncovered_now"] is True
    ran = CrewShift.objects.get(pk=running.json()["id"])
    assert ran.status == CrewShift.STATUS_SCHEDULED and ran.ends_at <= timezone.now()
    future = CrewShift.objects.get(pk=later.json()["id"])
    assert future.status == CrewShift.STATUS_CANCELLED and "Left the NGO" in future.cancel_reason


def test_a_deactivated_crew_members_shift_cannot_be_edited(client, world, driver):
    h = world.ngo_one()
    start = timezone.now() + timedelta(days=1)
    shift = CrewShift.objects.create(
        ngo=world.one.ngo,
        crew_member=driver,
        ambulance=world.ambulance,
        role="driver",
        starts_at=start,
        ends_at=start + timedelta(hours=8),
    )
    driver.deactivate(reason="left")
    response = client.patch(f"{SHIFTS}{shift.pk}/", {"note": "x"}, content_type="application/json", **h)
    assert response.status_code == 400 and response.json()["code"] == "crew_inactive"


def test_a_shift_on_an_ambulance_out_of_the_fleet_stays_on_the_rota(client, world, driver):
    h = world.ngo_one()
    assert (
        post(client, SHIFTS, h, _shift(driver, world.ambulance, timezone.now() - timedelta(hours=1))).status_code
        == 201
    )
    assert (
        post(client, f"/api/ngo/ambulances/{world.ambulance.pk}/deactivate/", h, {"reason": "Crashed"}).status_code
        == 200
    )
    day = client.get("/api/ngo/rota/", **h).json()
    assert [s["crew_member"]["name"] for s in day["on_call"]] == ["Imran Driver"]
    assert day["on_call"][0]["ambulance"]["registration_number"] == world.ambulance.registration_number


def test_another_days_rota_says_nothing_about_now(client, world, driver):
    h = world.ngo_one()
    assert (
        post(client, SHIFTS, h, _shift(driver, world.ambulance, timezone.now() - timedelta(hours=1))).status_code
        == 201
    )
    tomorrow = (timezone.localdate() + timedelta(days=2)).isoformat()
    vehicle = client.get("/api/ngo/rota/", {"date": tomorrow}, **h).json()["ambulances"][0]
    assert vehicle["on_duty_now"] is None and vehicle["uncovered_now"] is None


def _expiring_record(world, **holder):
    return TrainingRecord.objects.create(
        ngo=world.one.ngo,
        course="BLS",
        completed_on=timezone.localdate() - timedelta(days=700),
        expires_on=timezone.localdate() + timedelta(days=5),
        **holder,
    )


def test_no_refresher_task_for_someone_who_has_left(world, driver):
    record = _expiring_record(world, crew_member=driver)
    with bypass_rls():
        band_services.generate_supply_and_training_tasks()
    task = NgoTask.objects.get(task_type=NgoTask.TYPE_CERTIFICATION_EXPIRING, training_record=record)
    driver.deactivate(reason="left")
    with bypass_rls():
        counts = band_services.generate_supply_and_training_tasks()
    assert counts[NgoTask.TYPE_CERTIFICATION_EXPIRING] == 0
    task.refresh_from_db()
    assert task.status not in NgoTask.OPEN_STATUSES


def test_a_training_record_is_not_added_for_a_deactivated_crew_member(client, world, driver):
    driver.deactivate(reason="left")
    response = post(
        client,
        "/api/ngo/training-records/",
        world.ngo_one(),
        {
            "crew_member": str(driver.pk),
            "course": "BLS",
            "provider": "Rescue 1122",
            "completed_on": timezone.localdate().isoformat(),
        },
    )
    assert response.status_code == 400 and "crew_member" in response.json()
