"""Review batch 47: her day after the birth and the handover desk.

* An antenatal reminder takes no action and no task once she has given birth
  (the episode stays active postnatally).
* Her home and exercise list no antenatal plan's activities after the birth.
* Her data export freezes the gestational age at the birth.
* A handover addressed to someone deactivated: refused at submit, and anyone
  but its author may acknowledge one submitted before the deactivation.
* The handover prefill keeps the sickest when it has to cut the list.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.modules.pregnancy.adherence.tests.test_adherence import plan  # noqa: F401 - fixture
from momcare_platform.modules.pregnancy.clinical_tasks import prefill as prefill_module
from momcare_platform.modules.pregnancy.clinical_tasks.tests.test_phase17_handovers import _draft, high_reading
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord
from momcare_platform.modules.pregnancy.privacy.data_export import build_sections
from momcare_platform.modules.pregnancy.reminders.tests.test_phase17_reminders import action_url, at_weeks, post

pytestmark = pytest.mark.django_db


def give_birth(clinic, days_ago: int = 28) -> None:
    BirthRecord.objects.create(
        organization=clinic.a.org,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        delivered_at=timezone.now() - timedelta(days=days_ago),
        place="this_facility",
        mode="spontaneous_vaginal",
        recorded_by=clinic.provider,
    )


def test_an_antenatal_reminder_takes_no_action_or_task_after_the_birth(client, clinic):
    at_weeks(clinic.pregnancy, 26)
    give_birth(clinic)
    refused = post(
        client,
        action_url(clinic.pregnancy, "gdm_screen"),
        clinic.provider_auth,
        {"action": "deferred", "deferred_until": str(timezone.localdate() + timedelta(days=3))},
    )
    assert refused.status_code == 409 and refused.json()["code"] == "postnatal_phase"
    clinic.provider.locations.add(clinic.patient.location)
    task = post(client, f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/gdm_screen/task/", clinic.provider_auth, {})
    assert task.status_code == 409 and task.json()["code"] == "postnatal_phase"
    listed = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/", **clinic.provider_auth).json()
    gdm = next(r for r in listed["reminders"] if r["code"] == "gdm_screen")
    assert gdm["actions_allowed"] is False


def test_no_antenatal_exercise_is_listed_after_the_birth(client, clinic, plan):  # noqa: F811
    assert client.get("/api/my-exercise/", **clinic.mother_auth).json()["items"]
    give_birth(clinic)
    assert client.get("/api/my-exercise/", **clinic.mother_auth).json()["items"] == []
    home = client.get("/api/my-home/", **clinic.mother_auth).json()
    assert home["today"]["exercise"] == []
    logged = client.post(
        "/api/my-exercise/log/", data={"item_key": "walking"}, content_type="application/json", **clinic.mother_auth
    )
    assert logged.status_code == 400


def test_her_export_freezes_the_gestational_age_at_the_birth(clinic):
    # A term birth (EDD = the birth day) four weeks ago: 40w0d, never 44w.
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(edd=timezone.localdate() - timedelta(days=28), lmp=None)
    give_birth(clinic, days_ago=28)
    sections = dict(build_sections(clinic.patient.user))
    rows: list = sections["pregnancies"]  # type: ignore[assignment]
    row = next(r for r in rows if r["patient_id"] == clinic.patient.pk)
    assert row["gestational_age_today"].startswith("40")


def test_a_handover_to_someone_deactivated_is_refused_at_submit(client, ward):
    draft, _task = _draft(client, ward)
    ward.care_manager.staff.deactivate()
    refused = client.post(f"/api/handovers/{draft['id']}/submit/", content_type="application/json", **ward.nurse_auth)
    assert refused.status_code == 409 and refused.json()["code"] == "recipient_inactive"


def test_a_submitted_handover_whose_recipient_left_can_be_acknowledged(client, ward):
    draft, _task = _draft(client, ward)
    url = f"/api/handovers/{draft['id']}/"
    assert client.post(f"{url}submit/", content_type="application/json", **ward.nurse_auth).status_code == 200
    ward.care_manager.staff.deactivate()
    own = client.post(f"{url}acknowledge/", content_type="application/json", **ward.nurse_auth)
    assert own.status_code == 403 and own.json()["code"] == "own_handover"
    taken = client.post(f"{url}acknowledge/", content_type="application/json", **ward.provider_auth)
    assert taken.status_code == 200, taken.content
    assert taken.json()["status"] == "acknowledged"


def test_the_prefill_keeps_the_sickest_when_it_cuts_the_list(client, ward, monkeypatch):
    monkeypatch.setattr(prefill_module, "MAX_HANDOVER_ITEMS", 1)
    # Her name sorts last; the other woman has only an open task.
    Patient.objects.filter(pk=ward.patient.pk).update(first_name="Zz")
    high_reading(ward.pregnancy)
    assert (
        client.post(
            "/api/tasks/",
            data={"title": "Book OGTT", "patient": str(ward.neighbour.pk)},
            content_type="application/json",
            **ward.nurse_auth,
        ).status_code
        == 201
    )
    body = client.get("/api/handovers/prefill/", {"location": str(ward.main.pk)}, **ward.nurse_auth).json()
    assert body["truncated"] is True
    assert [i["patient"]["id"] for i in body["items"]] == [str(ward.patient.pk)]
