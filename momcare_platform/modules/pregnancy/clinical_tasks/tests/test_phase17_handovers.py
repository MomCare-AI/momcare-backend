"""SBAR shift handovers (Phase 17, design C7): the deterministic prefill, the
draft -> submitted -> acknowledged flow, immutability, who sees what, and the
transfer rule for tasks and handovers (kept with the sender, her open tasks
cancelled)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.media.tests.fixtures import enrolled_mother
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask, HandoverItem, ShiftHandover
from momcare_platform.modules.pregnancy.reminders.models import ClinicalReminderAction
from momcare_platform.modules.pregnancy.transfers.models import PatientTransferEvent
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

pytestmark = pytest.mark.django_db

HIGH = {"systolic_bp": 182, "diastolic_bp": 121, "heart_rate": 118, "hemoglobin": Decimal("10.9")}


def post(client, url, headers, body=None):
    return client.post(url, data=body or {}, content_type="application/json", **headers)


def patch(client, url, headers, body):
    return client.patch(url, data=body, content_type="application/json", **headers)


def shift() -> dict:
    now = timezone.now()
    return {"shift_start": (now - timedelta(hours=8)).isoformat(), "shift_end": now.isoformat()}


def high_reading(pregnancy) -> None:
    VitalReading.objects.create(
        pregnancy=pregnancy,
        source=VitalReading.SOURCE_MANUAL,
        recorded_at=timezone.now() - timedelta(minutes=10),
        **HIGH,
    )


def test_the_prefill_lists_who_needs_watching_with_the_facts_written(client, ward):
    high_reading(ward.pregnancy)  # High risk + a live vitals alert
    task = post(client, "/api/tasks/", ward.nurse_auth, {"title": "Book OGTT", "patient": str(ward.neighbour.pk)})
    assert task.status_code == 201
    quiet = enrolled_mother(ward.a.org, "quiet@clinic.test", first_name="Quiet")  # nothing to hand over
    quiet.refresh_from_db()
    response = client.get("/api/handovers/prefill/", {"location": str(ward.main.pk)}, **ward.nurse_auth)
    assert response.status_code == 200, response.content
    body = response.json()
    by_patient = {item["patient"]["id"]: item for item in body["items"]}
    assert set(by_patient) == {str(ward.patient.pk), str(ward.neighbour.pk)}
    first = body["items"][0]  # the sickest first
    assert first["patient"]["id"] == str(ward.patient.pk)
    assert set(first["why"]) >= {"live_alert", "high_risk"}
    assert "Live High vitals alert" in first["situation"] and "182" in first["situation"]
    assert first["assessment"].startswith("Current risk High")
    assert "20w" in first["background"]
    neighbour = by_patient[str(ward.neighbour.pk)]
    assert neighbour["why"] == ["open_task"] and "Book OGTT" in neighbour["recommendation"]
    assert neighbour["task_ids"] == [task.json()["id"]]
    assert "not AI" in body["rule"]
    # Another hospital's or an uncovered branch: not found.
    assert client.get("/api/handovers/prefill/", {"location": str(ward.main.pk)}, **ward.other_auth).status_code == 404
    assert client.get("/api/handovers/prefill/", {"location": str(ward.main.pk)}, **ward.east_auth).status_code == 404


def test_an_overdue_contact_puts_her_on_the_prefill(client, ward):
    today = timezone.localdate()
    Pregnancy.objects.filter(pk=ward.pregnancy.pk).update(
        edd=today + timedelta(days=280 - 28 * 7 - 2), lmp=None, created_at=timezone.now() - timedelta(weeks=10)
    )
    items = client.get("/api/handovers/prefill/", {"location": str(ward.main.pk)}, **ward.nurse_auth).json()["items"]
    assert [i["why"] for i in items] == [["overdue_contact"]]
    assert "WHO contact 3 (around 26 weeks) is overdue" in items[0]["situation"]


def test_the_prefill_costs_a_fixed_number_of_queries(client, ward):
    high_reading(ward.pregnancy)

    def count() -> int:
        with CaptureQueriesContext(connection) as ctx:
            response = client.get("/api/handovers/prefill/", {"location": str(ward.main.pk)}, **ward.nurse_auth)
            assert response.status_code == 200
        return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT"))

    count()
    before = count()
    for n in range(3):
        mother = enrolled_mother(ward.a.org, f"sick{n}@clinic.test", first_name=f"Sick{n}")
        mother.refresh_from_db()
        high_reading(mother.current_pregnancy)
        post(client, "/api/tasks/", ward.nurse_auth, {"title": f"Check {n}", "patient": str(mother.pk)})
    assert (
        len(client.get("/api/handovers/prefill/", {"location": str(ward.main.pk)}, **ward.nurse_auth).json()["items"])
        == 4
    )
    assert count() == before


def _draft(client, ward, **extra):
    task = post(
        client, "/api/tasks/", ward.nurse_auth, {"title": "Recheck BP", "patient": str(ward.patient.pk)}
    ).json()
    body = {
        "location": str(ward.main.pk),
        "to_staff": str(ward.care_manager.staff.pk),
        **shift(),
        "note": "Quiet night apart from bed 4.",
        "items": [
            {
                "patient": str(ward.patient.pk),
                "situation": "BP 182/121 at 02:00.",
                "background": "20 weeks, chronic hypertension.",
                "assessment": "High risk.",
                "recommendation": "Recheck at 06:00; call the registrar if above 160/110.",
                "task_ids": [task["id"]],
            }
        ],
        **extra,
    }
    response = post(client, "/api/handovers/", ward.nurse_auth, body)
    assert response.status_code == 201, response.content
    return response.json(), task


def test_draft_submit_acknowledge(client, ward):
    draft, task = _draft(client, ward)
    assert draft["status"] == "draft" and draft["item_count"] == 1
    item = draft["items"][0]
    assert item["patient"]["name"] == ward.patient.full_name and item["tasks"][0]["id"] == task["id"]
    url = f"/api/handovers/{draft['id']}/"
    # A draft is its author's alone.
    assert client.get(url, **ward.cm_auth).status_code == 404
    assert client.get("/api/handovers/", **ward.admin_auth).json()["count"] == 0
    # The author edits it (the item list is replaced as a whole).
    edited = patch(
        client, url, ward.nurse_auth, {"items": [{"patient": str(ward.neighbour.pk), "situation": "Well."}]}
    )
    assert edited.status_code == 200, edited.content
    assert [i["patient"]["id"] for i in edited.json()["items"]] == [str(ward.neighbour.pk)]
    assert patch(client, url, ward.cm_auth, {"note": "x"}).status_code == 404

    submitted = post(client, f"{url}submit/", ward.nurse_auth)
    assert submitted.status_code == 200 and submitted.json()["status"] == "submitted"
    told = Notification.objects.get(recipient=ward.care_manager, notification_type="handover_received")
    assert told.target == {"kind": "handover", "id": draft["id"]}
    # Immutable once submitted.
    assert patch(client, url, ward.nurse_auth, {"note": "x"}).status_code == 409
    assert post(client, f"{url}submit/", ward.nurse_auth).status_code == 409
    # Seen across the branch; acknowledged only by its recipient.
    assert client.get(url, **ward.provider_auth).status_code == 200
    assert client.get(url, **ward.east_auth).status_code == 404
    refused = post(client, f"{url}acknowledge/", ward.provider_auth)
    assert refused.status_code == 403 and refused.json()["code"] == "not_recipient"
    acknowledged = post(client, f"{url}acknowledge/", ward.cm_auth)
    assert acknowledged.status_code == 200
    assert acknowledged.json()["status"] == "acknowledged"
    assert acknowledged.json()["acknowledged_by"]["id"] == str(ward.care_manager.pk)
    assert post(client, f"{url}acknowledge/", ward.cm_auth).status_code == 409
    listed = client.get("/api/handovers/", {"mine": "received"}, **ward.cm_auth).json()
    assert [h["id"] for h in listed["results"]] == [draft["id"]] and listed["results"][0]["item_count"] == 1
    assert client.get(url, **ward.other_auth).status_code == 404


def test_an_open_handover_is_acknowledged_by_the_next_shift_not_its_author(client, ward):
    draft, _task = _draft(client, ward, to_staff=None)
    url = f"/api/handovers/{draft['id']}/"
    post(client, f"{url}submit/", ward.nurse_auth)
    assert post(client, f"{url}acknowledge/", ward.nurse_auth).json()["code"] == "own_handover"
    assert post(client, f"{url}acknowledge/", ward.provider_auth).status_code == 200


@pytest.mark.parametrize(
    "change",
    [
        {"items": [{"patient": "00000000-0000-0000-0000-000000000000", "situation": "x"}]},
        {"items": [{"patient": "{other}", "situation": "x"}]},
        {"items": [{"patient": "{patient}"}]},
        {"items": [{"patient": "{patient}", "situation": "x"}, {"patient": "{patient}", "situation": "y"}]},
        {"items": [{"patient": "{neighbour}", "situation": "x", "task_ids": ["{task}"]}]},
        {"items": [{"patient": "{patient}", "situation": "x", "sbar": "y"}]},
        {"shift_end": "{before_start}"},
        {"shift_start": "{long_ago}"},
        {"to_staff": "{self}"},
        {"to_staff": "{other_staff}"},
        {"location": "{east}"},
        # Year 1 east of UTC was stored as a BC timestamp the re-read could not load (a 500).
        {"shift_start": "0001-01-01T01:00:00", "shift_end": "0001-01-01T02:00:00"},
    ],
)
def test_bad_handovers_are_refused(client, ward, change):
    task = post(client, "/api/tasks/", ward.nurse_auth, {"title": "t", "patient": str(ward.patient.pk)}).json()
    now = timezone.now()
    values = {
        "{other}": str(ward.other_patient.pk),
        "{patient}": str(ward.patient.pk),
        "{neighbour}": str(ward.neighbour.pk),
        "{task}": task["id"],
        "{before_start}": (now - timedelta(hours=9)).isoformat(),
        "{long_ago}": (now - timedelta(hours=30)).isoformat(),
        "{self}": str(ward.nurse.staff.pk),
        "{other_staff}": str(ward.other_provider.staff.pk),
        "{east}": str(ward.east.pk),
    }

    def fill(value):
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fill(v) for v in value]
        return values.get(value, value)

    body = {"location": str(ward.main.pk), **shift(), **fill(change)}
    response = post(client, "/api/handovers/", ward.nurse_auth, body)
    assert response.status_code == 400, response.content
    assert not ShiftHandover.objects.exists()


def test_an_administrator_with_a_staff_record_still_sees_every_submitted_handover(client, ward):
    from momcare_platform.core.staff.models import Staff  # noqa: PLC0415

    draft, _task = _draft(client, ward)
    post(client, f"/api/handovers/{draft['id']}/submit/", ward.nurse_auth)
    Staff.objects.create(user=ward.a.admin, employee_id="ADMIN-EMP")
    listed = client.get("/api/handovers/", **ward.admin_auth).json()
    assert [h["id"] for h in listed["results"]] == [draft["id"]]
    assert client.get(f"/api/handovers/{draft['id']}/", **ward.admin_auth).status_code == 200


def test_only_staff_members_write_handovers(client, ward):
    response = post(client, "/api/handovers/", ward.admin_auth, {"location": str(ward.main.pk), **shift()})
    assert response.status_code == 403 and response.json()["code"] == "not_staff"
    assert client.get("/api/handovers/", **ward.mother_auth).status_code == 403


# ── Transfer: kept with the sender, her open tasks cancelled ─────────────────


def test_a_transfer_cancels_her_open_tasks_and_keeps_the_senders_records(client, world, requested):
    from momcare_platform.modules.pregnancy.clinical_tasks import services as task_services  # noqa: PLC0415

    sender_org = world.sender.org
    pregnancy = world.pregnancy
    location = world.patient.location
    open_task = task_services.create_task(
        organization_id=sender_org.pk,
        location=location,
        title="Recheck BP",
        patient=world.patient,
        pregnancy=pregnancy,
        created_by=world.provider,
    )
    done_task = task_services.create_task(
        organization_id=sender_org.pk,
        location=location,
        title="Done",
        patient=world.patient,
        created_by=world.provider,
    )
    task_services.complete_task(done_task, by=world.provider)
    handover = task_services.create_handover(
        organization_id=sender_org.pk,
        location=location,
        from_staff=world.provider.staff,
        data={"shift_start": timezone.now() - timedelta(hours=8), "shift_end": timezone.now()},
        items=[{"patient": world.patient, "situation": "BP high overnight."}],
    )
    action = ClinicalReminderAction.objects.create(
        organization=sender_org,
        patient=world.patient,
        pregnancy=pregnancy,
        code="ifa_counselling",
        action="done",
        done_on=timezone.localdate(),
        recorded_by=world.provider,
    )

    accepted = post(
        client,
        f"/api/patient-transfers/{requested['id']}/accept/",
        world.receiver_auth,
        {"location": str(world.r_branch.id), "mrn": "RCV-0042"},
    )
    assert accepted.status_code == 200, accepted.content

    open_task.refresh_from_db()
    done_task.refresh_from_db()
    assert open_task.status == "cancelled" and "transferred" in open_task.cancel_reason
    assert open_task.organization_id == sender_org.pk  # kept with the sender
    assert done_task.status == "done"
    event = PatientTransferEvent.objects.get(transfer_id=requested["id"], kind="tasks_cancelled")
    assert event.data == {"count": 1}
    assert accepted.json()["summary"]["tasks_cancelled"] == 1
    # Her reminder history moved with her record; the receiver reads it.
    action.refresh_from_db()
    assert action.organization_id == world.receiver.org.pk
    body = client.get(f"/api/pregnancies/{pregnancy.pk}/reminders/", **world.r_provider_auth).json()
    ifa = next(r for r in body["reminders"] if r["code"] == "ifa_counselling")
    assert ifa["state"] == "done" and ifa["current_action"]["id"] == str(action.pk)
    # Recorded by the sender's provider: not named to the receiver.
    assert ifa["current_action"]["recorded_by"] is None
    # The sender still reads its task and handover, with her name as copied.
    task = client.get(f"/api/tasks/{open_task.pk}/", **world.sender_auth).json()
    assert task["patient"] == {
        "id": str(world.patient.pk),
        "name": world.patient.full_name,
        "mrn": None,
        "on_this_record": False,
    }
    ShiftHandover.objects.filter(pk=handover.pk).update(status="submitted", submitted_at=timezone.now())
    item = client.get(f"/api/handovers/{handover.pk}/", **world.sender_auth).json()["items"][0]
    assert item["patient"]["name"] == world.patient.full_name and item["patient"]["on_this_record"] is False
    assert HandoverItem.objects.get(handover=handover).organization_id == sender_org.pk
    # The receiver sees none of the sender's tasks.
    assert client.get(f"/api/tasks/{open_task.pk}/", **world.receiver_auth).status_code == 404
    assert ClinicalTask.objects.filter(organization=world.receiver.org).count() == 0


def test_the_prefill_never_shows_a_task_the_caller_cannot_open(client, ward):
    """A branch-A nurse saw the title of a branch-B task that /api/tasks/{id}/
    answers 404 for, and submitting the prefill unchanged was then refused."""
    hidden = ClinicalTask.objects.create(
        organization=ward.a.org,
        location=ward.east,
        patient=ward.neighbour,
        pregnancy=ward.neighbour.current_pregnancy,
        patient_name="Neighbour",
        title="East wing follow-up",
        created_by=ward.east_nurse,
    )
    assert client.get(f"/api/tasks/{hidden.pk}/", **ward.nurse_auth).status_code == 404
    response = client.get("/api/handovers/prefill/", {"location": str(ward.main.pk)}, **ward.nurse_auth)
    assert response.status_code == 200, response.content
    assert "East wing follow-up" not in str(response.json())
    assert str(hidden.pk) not in str(response.json())
