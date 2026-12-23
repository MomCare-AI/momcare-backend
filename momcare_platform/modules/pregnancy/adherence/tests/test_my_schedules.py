"""Her medicine schedules for local reminders: ``GET /api/my-medicines/schedules/``.

Read-only, hers only, through her active pregnancy (enrolment required, like
her doses); the slot times are in her location's zone, named in the body.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from momcare_platform.core.ngo.tests.fixtures import MOTHER_PASSWORD, make_app_mother
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.adherence import services
from momcare_platform.modules.pregnancy.adherence.models import MedicationSchedule
from momcare_platform.modules.pregnancy.care_plans.models import CarePlan, CarePlanMedication
from momcare_platform.modules.pregnancy.shared import local_today

URL = "/api/my-medicines/schedules/"
DOSES = "/api/my-medicines/doses/"


def medicine(pregnancy, by, text="Iron 60 mg + folic acid 400 mcg, once daily"):
    today = local_today(pregnancy)
    plan = CarePlan.objects.filter(pregnancy=pregnancy).first() or CarePlan.objects.create(
        pregnancy=pregnancy,
        month_number=5,
        period_start=today - timedelta(days=10),
        period_end=today + timedelta(days=19),
    )
    return CarePlanMedication.objects.create(care_plan=plan, text=text, added_by=by)


def schedule(pregnancy, by, *, times=("08:00",), start=None, end=None, text="Iron 60 mg"):
    today = local_today(pregnancy)
    return services.save_schedule(
        medicine(pregnancy, by, text), times=list(times), start_date=start or today, end_date=end, by=by
    )


@pytest.fixture
def karachi(clinic):
    location = clinic.location
    location.timezone = "Asia/Karachi"
    location.save(update_fields=["timezone"])
    clinic.pregnancy.patient.location.refresh_from_db()
    return clinic


def test_she_sees_her_running_schedules_in_her_zone(client, karachi):
    clinic = karachi
    today = local_today(clinic.pregnancy)
    iron = schedule(clinic.pregnancy, clinic.provider, times=("20:00", "08:00"), text="Iron 60 mg")
    calcium = schedule(
        clinic.pregnancy,
        clinic.provider,
        times=("13:00",),
        start=today,
        end=today + timedelta(days=30),
        text="Calcium",
    )
    response = client.get(URL, **clinic.mother_auth)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["time_zone"] == "Asia/Karachi"
    assert body["today"] == str(today)
    assert body["results"] == [
        {
            "id": str(iron.pk),
            "medicine": "Iron 60 mg",
            "times": ["08:00", "20:00"],
            "start_date": str(today),
            "end_date": None,
        },
        {
            "id": str(calcium.pk),
            "medicine": "Calcium",
            "times": ["13:00"],
            "start_date": str(today),
            "end_date": str(today + timedelta(days=30)),
        },
    ]
    # The same medicine text and slot times as her doses screen.
    doses = client.get(DOSES, **clinic.mother_auth).json()["doses"]
    assert {(d["medication"], d["slot"]) for d in doses} == {
        ("Iron 60 mg", "08:00"),
        ("Iron 60 mg", "20:00"),
        ("Calcium", "13:00"),
    }
    # Nothing staff-side.
    for row in body["results"]:
        assert set(row) == {"id", "medicine", "times", "start_date", "end_date"}


def test_a_future_schedule_is_listed_so_her_phone_can_set_it_ahead(client, clinic):
    today = local_today(clinic.pregnancy)
    later = schedule(clinic.pregnancy, clinic.provider, start=today + timedelta(days=3))
    assert [r["id"] for r in client.get(URL, **clinic.mother_auth).json()["results"]] == [str(later.pk)]


def test_ended_stopped_and_removed_schedules_never_appear(client, clinic):
    today = local_today(clinic.pregnancy)
    running = schedule(clinic.pregnancy, clinic.provider, text="Running")
    ended = schedule(clinic.pregnancy, clinic.provider, start=today, end=today, text="Ends today")
    stopped = schedule(clinic.pregnancy, clinic.provider, text="Stopped")
    services.stop_schedule(stopped, by=clinic.provider, reason="")
    # A schedule that ended yesterday (its start in the past, as it once ran).
    finished = schedule(clinic.pregnancy, clinic.provider, text="Finished")
    MedicationSchedule.objects.filter(pk=finished.pk).update(
        start_date=today - timedelta(days=10), end_date=today - timedelta(days=1)
    )
    # A medicine removed from the plan whose schedule row was left active.
    orphan = schedule(clinic.pregnancy, clinic.provider, text="Removed")
    CarePlanMedication.objects.filter(pk=orphan.medication_id).update(is_active=False)

    ids = [r["id"] for r in client.get(URL, **clinic.mother_auth).json()["results"]]
    assert ids == [str(running.pk), str(ended.pk)]


def test_another_womans_or_another_hospitals_schedule_never_appears(client, clinic):
    mine = schedule(clinic.pregnancy, clinic.provider)
    neighbours = schedule(clinic.neighbour.current_pregnancy, clinic.provider)
    faraway = schedule(clinic.other_patient.current_pregnancy, clinic.other_provider)

    def ids(auth):
        return [r["id"] for r in client.get(URL, **auth).json()["results"]]

    assert ids(clinic.mother_auth) == [str(mine.pk)]
    assert ids(clinic.neighbour_auth) == [str(neighbours.pk)]
    assert ids(clinic.other_mother_auth) == [str(faraway.pk)]


def test_a_schedule_carrying_another_hospital_never_appears(client, clinic):
    """Scope before lookup: her own pregnancy's schedule stamped with another
    hospital (a row a transfer failed to move) is not hers to read here."""
    stray = schedule(clinic.pregnancy, clinic.provider)
    MedicationSchedule.objects.filter(pk=stray.pk).update(organization=clinic.b.org)
    assert client.get(URL, **clinic.mother_auth).json()["results"] == []


def test_staff_and_other_roles_are_refused(client, clinic):
    schedule(clinic.pregnancy, clinic.provider)
    for auth in (clinic.provider_auth, clinic.nurse_auth, clinic.admin_auth, clinic.other_auth):
        assert client.get(URL, **auth).status_code == 403
    assert client.get(URL).status_code == 401


def test_not_enrolled_or_episode_ended_is_refused_like_her_doses(client, clinic, auth):
    make_app_mother("waiting@mother.test")
    waiting = auth("waiting@mother.test", MOTHER_PASSWORD)
    for url in (URL, DOSES):
        refused = client.get(url, **waiting)
        assert refused.status_code == 403 and refused.json()["code"] == "enrolment_required"

    schedule(clinic.pregnancy, clinic.provider)
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(status=Pregnancy.STATUS_DELIVERED)
    for url in (URL, DOSES):
        refused = client.get(url, **clinic.mother_auth)
        assert refused.status_code == 403 and refused.json()["code"] == "enrolment_required"


def test_query_count_does_not_grow_with_schedules(client, clinic):
    schedule(clinic.pregnancy, clinic.provider, text="One")
    client.get(URL, **clinic.mother_auth)  # warm caches (org status, session)
    with CaptureQueriesContext(connection) as one:
        assert len(client.get(URL, **clinic.mother_auth).json()["results"]) == 1
    for n in range(4):
        schedule(clinic.pregnancy, clinic.provider, times=("08:00", "20:00"), text=f"More {n}")
    with CaptureQueriesContext(connection) as five:
        assert len(client.get(URL, **clinic.mother_auth).json()["results"]) == 5
    assert len(five) == len(one)
