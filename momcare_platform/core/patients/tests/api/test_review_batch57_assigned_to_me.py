"""Review batch 57: ``?assigned_to=me`` follows her active pregnancy, once.

Through the reverse join a woman came out once per pregnancy the caller was on
(a re-enrolled mother listed and counted twice) and a past episode made her
"mine" while another nurse cares for her now."""

from datetime import date, timedelta

import pytest
from django.conf import settings

from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.core.patients.tests.api.test_patients import PATIENTS, RECENT_LMP, post_patient

pytestmark = pytest.mark.django_db


def _second_episode(patient, *, nurse):
    old = patient.current_pregnancy
    Pregnancy.objects.filter(pk=old.pk).update(status=Pregnancy.STATUS_DELIVERED)
    return Pregnancy.objects.create(
        patient=patient, lmp=date.today() - timedelta(weeks=10), edd=date.today() + timedelta(weeks=30), nurse=nurse
    )


def test_a_mother_on_two_of_my_episodes_is_listed_and_counted_once(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Twice Mine Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@twicemine.test")
    response = post_patient(
        client,
        auth(hospital.admin.email),
        first_name="Once",
        national_id="61101-5555555-1",
        pregnancy={"lmp": RECENT_LMP.isoformat(), "nurse": str(nurse.staff.id)},
    )
    patient = Patient.objects.get(pk=response.json()["id"])
    _second_episode(patient, nurse=nurse.staff)
    headers = auth("nurse@twicemine.test")

    body = client.get(f"{PATIENTS}?assigned_to=me", **headers).json()
    assert [row["full_name"] for row in body["results"]] == ["Once Bibi"] and body["count"] == 1
    kpis = client.get(f"{PATIENTS}dashboard-kpis/?assigned_to=me", **headers).json()
    assert kpis["total_patients"] == 1


def test_a_past_episode_does_not_make_her_mine(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Past Mine Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@pastmine.test")
    now_nurse = make_staff(hospital.org, settings.ROLE_NURSE, "now@pastmine.test")
    response = post_patient(
        client,
        auth(hospital.admin.email),
        first_name="Moved",
        national_id="61101-5555555-2",
        pregnancy={"lmp": RECENT_LMP.isoformat(), "nurse": str(nurse.staff.id)},
    )
    _second_episode(Patient.objects.get(pk=response.json()["id"]), nurse=now_nurse.staff)

    assert client.get(f"{PATIENTS}?assigned_to=me", **auth("nurse@pastmine.test")).json()["count"] == 0
    mine = client.get(f"{PATIENTS}?assigned_to=me", **auth("now@pastmine.test")).json()
    assert [row["full_name"] for row in mine["results"]] == ["Moved Bibi"]
