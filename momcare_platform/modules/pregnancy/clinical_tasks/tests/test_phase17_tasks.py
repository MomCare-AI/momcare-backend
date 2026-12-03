"""The clinician's task inbox (Phase 17, design C7): writing, assigning,
filtering, completing and cancelling tasks; branch reach; tenancy; validation;
fixed query counts."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask

pytestmark = pytest.mark.django_db


def post(client, url, headers, body=None):
    return client.post(url, data=body or {}, content_type="application/json", **headers)


def patch(client, url, headers, body):
    return client.patch(url, data=body, content_type="application/json", **headers)


def new_task(client, ward, headers=None, **body):
    payload = {"title": "Recheck BP at 6 pm", "patient": str(ward.patient.pk), **body}
    response = post(client, "/api/tasks/", headers or ward.nurse_auth, payload)
    assert response.status_code == 201, response.content
    return response.json()


def test_a_nurse_writes_a_task_for_the_provider_who_is_told_in_app(client, ward):
    due = (timezone.now() + timedelta(hours=3)).isoformat()
    task = new_task(
        client, ward, assigned_to=str(ward.provider.staff.pk), priority="urgent", due_at=due, detail="Re-measure."
    )
    assert task["status"] == "open" and task["priority"] == "urgent" and task["source"] == "manual"
    assert task["patient"] == {
        "id": str(ward.patient.pk),
        "name": ward.patient.full_name,
        "mrn": ward.patient.mrn,
        "on_this_record": True,
    }
    assert task["pregnancy_id"] == str(ward.pregnancy.pk)
    assert task["location"]["id"] == str(ward.main.pk)
    assert task["assigned_to"]["user_id"] == str(ward.provider.pk)
    assert task["created_by"]["id"] == str(ward.nurse.pk)
    told = Notification.objects.get(recipient=ward.provider, notification_type=Notification.TYPE_TASK_ASSIGNED)
    assert told.target == {"kind": "task", "id": task["id"]} and "Recheck BP" in told.message
    # Not an alert: no email, no ladder.
    from momcare_platform.core.notifications.models import EmailOutbox  # noqa: PLC0415

    assert not EmailOutbox.objects.exists()
    # Assigning yourself tells nobody.
    new_task(client, ward, ward.provider_auth, assigned_to=str(ward.provider.staff.pk))
    assert Notification.objects.filter(notification_type=Notification.TYPE_TASK_ASSIGNED).count() == 1


def test_filters_and_the_inbox_order(client, ward):
    soon = (timezone.now() + timedelta(minutes=1)).isoformat()  # still today
    mine = new_task(client, ward, title="Book OGTT", assigned_to=str(ward.nurse.staff.pk), priority="soon")
    urgent = new_task(client, ward, title="Call her husband", priority="urgent", due_at=soon)
    routine = new_task(client, ward, title="Restock cuffs", patient=None, location=str(ward.main.pk))
    done = new_task(client, ward, title="Done already")
    post(client, f"/api/tasks/{done['id']}/complete/", ward.nurse_auth, {"note": "Rang her."})
    ClinicalTask.objects.filter(pk=mine["id"]).update(due_at=timezone.now() - timedelta(hours=1))

    listed = client.get("/api/tasks/", **ward.nurse_auth).json()
    # Open first, urgent before soon before routine; the closed one last.
    assert [t["id"] for t in listed["results"]] == [urgent["id"], mine["id"], routine["id"], done["id"]]

    def ids(**params):
        response = client.get("/api/tasks/", params, **ward.nurse_auth)
        assert response.status_code == 200, response.content
        return {t["id"] for t in response.json()["results"]}

    assert ids(assigned_to="me") == {mine["id"]}
    assert ids(status="done") == {done["id"]}
    assert ids(due="overdue") == {mine["id"]}
    assert ids(due="today") == {urgent["id"]}
    assert ids(priority="urgent") == {urgent["id"]}
    assert routine["id"] not in ids(patient=str(ward.patient.pk))
    assert client.get("/api/tasks/", {"due": "someday"}, **ward.nurse_auth).status_code == 400
    assert client.get("/api/tasks/", {"status": "lost"}, **ward.nurse_auth).status_code == 400
    overdue = client.get(f"/api/tasks/{mine['id']}/", **ward.nurse_auth).json()
    assert overdue["is_overdue"] is True


def test_branch_reach_and_tenancy(client, ward):
    main_task = new_task(client, ward)
    east_assigned = new_task(client, ward, title="For the east nurse", assigned_to=str(ward.east_nurse.staff.pk))
    # The east-wing nurse covers only East Wing: a main-branch task is not found,
    # unless it is assigned to her.
    assert client.get(f"/api/tasks/{main_task['id']}/", **ward.east_auth).status_code == 404
    assert client.get(f"/api/tasks/{east_assigned['id']}/", **ward.east_auth).status_code == 200
    assert {t["id"] for t in client.get("/api/tasks/", **ward.east_auth).json()["results"]} == {east_assigned["id"]}
    # The hospital administrator sees all; another hospital nothing.
    assert client.get("/api/tasks/", **ward.admin_auth).json()["count"] == 2
    assert client.get(f"/api/tasks/{main_task['id']}/", **ward.other_auth).status_code == 404
    assert client.get("/api/tasks/", **ward.other_provider_auth).json()["count"] == 0
    assert post(client, f"/api/tasks/{main_task['id']}/complete/", ward.other_provider_auth).status_code == 404
    # Her app never reaches the inbox.
    assert client.get("/api/tasks/", **ward.mother_auth).status_code == 403


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"title": ""}, "title"),
        ({"title": "x" * 201}, "title"),
        ({"title": "Late", "due_at": "2000-01-01T10:00:00Z"}, "due_at"),
        ({"title": "Odd", "priority": "whenever"}, "priority"),
        ({"title": "Typo", "asigned_to": "me"}, "asigned_to"),
        ({"title": "Nobody", "assigned_to": "00000000-0000-0000-0000-000000000000"}, "assigned_to"),
        ({"title": "Ghost", "patient": "00000000-0000-0000-0000-000000000000"}, "patient"),
        ({"title": "Far", "location": "00000000-0000-0000-0000-000000000000"}, "location"),
    ],
)
def test_bad_tasks_are_refused(client, ward, body, field):
    response = post(client, "/api/tasks/", ward.nurse_auth, body)
    assert response.status_code == 400, response.content
    assert field in response.json()
    assert not ClinicalTask.objects.exists()


def test_cross_hospital_people_and_branches_are_refused(client, ward):
    for body, field in (
        ({"patient": str(ward.other_patient.pk)}, "patient"),
        ({"assigned_to": str(ward.other_provider.staff.pk)}, "assigned_to"),
        ({"location": str(ward.other_patient.location_id)}, "location"),
        # A branch of her own hospital she does not cover.
        ({"location": str(ward.east.pk), "patient": None}, "location"),
    ):
        response = post(client, "/api/tasks/", ward.nurse_auth, {"title": "x", **body})
        assert response.status_code == 400 and field in response.json(), (body, response.content)
    # The administrator must say where a task without a patient belongs.
    response = post(client, "/api/tasks/", ward.admin_auth, {"title": "Restock"})
    assert response.status_code == 400 and response.json()["code"] == "location_required"
    assert not ClinicalTask.objects.exists()


def test_reassign_complete_cancel(client, ward):
    task = new_task(client, ward)
    url = f"/api/tasks/{task['id']}/"
    changed = patch(client, url, ward.cm_auth, {"assigned_to": str(ward.provider.staff.pk), "priority": "soon"})
    assert changed.status_code == 200 and changed.json()["priority"] == "soon"
    assert Notification.objects.filter(recipient=ward.provider, notification_type="task_assigned").count() == 1
    assert patch(client, url, ward.cm_auth, {}).status_code == 400
    done = post(client, f"{url}complete/", ward.provider_auth, {"note": "Normal on recheck."})
    assert done.status_code == 200
    body = done.json()
    assert body["status"] == "done" and body["completed_by"]["id"] == str(ward.provider.pk)
    assert body["completion_note"] == "Normal on recheck."
    assert patch(client, url, ward.cm_auth, {"title": "x"}).status_code == 409
    assert post(client, f"{url}cancel/", ward.cm_auth, {"reason": "x"}).status_code == 409
    other = new_task(client, ward)
    assert post(client, f"/api/tasks/{other['id']}/cancel/", ward.cm_auth, {}).status_code == 400
    cancelled = post(client, f"/api/tasks/{other['id']}/cancel/", ward.cm_auth, {"reason": "Duplicate."})
    assert cancelled.json()["status"] == "cancelled" and cancelled.json()["cancel_reason"] == "Duplicate."


def test_switched_off_tasks_answer_403(client, ward):
    ModuleRegistry.objects.create(
        organization=ward.a.org, module_key="clinical_tasks", display_name="x", is_active=False
    )
    refused = client.get("/api/tasks/", **ward.nurse_auth)
    assert refused.status_code == 403 and refused.json()["code"] == "feature_disabled"
    assert post(client, "/api/tasks/", ward.nurse_auth, {"title": "x"}).status_code == 403
    assert client.get("/api/tasks/", **ward.other_provider_auth).status_code == 200


def test_the_inbox_costs_a_fixed_number_of_queries(client, ward):
    new_task(client, ward, assigned_to=str(ward.provider.staff.pk))
    # One of each closed kind, so every relation the page reads is already in play.
    post(client, f"/api/tasks/{new_task(client, ward)['id']}/complete/", ward.provider_auth)
    post(client, f"/api/tasks/{new_task(client, ward)['id']}/cancel/", ward.provider_auth, {"reason": "Dup."})

    def count() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get("/api/tasks/", **ward.admin_auth).status_code == 200
        return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT"))

    count()
    before = count()
    for n in range(4):
        task = new_task(client, ward, title=f"Task {n}", assigned_to=str(ward.nurse.staff.pk))
        post(client, f"/api/tasks/{task['id']}/complete/", ward.provider_auth)
    assert count() == before
