"""One-way patient instructions and weekly tips (Phase 8, MC-033/035, MC-036/011)."""

from __future__ import annotations

from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.guidance.models import PatientInstruction, PregnancyTip
from momcare_platform.modules.pregnancy.guidance.tips_seed import TIPS


def instructions_url(pregnancy):
    return f"/api/pregnancies/{pregnancy.pk}/instructions/"


def send(client, auth, pregnancy, **body):
    body = {"category": "diet_note", "text": "Add a boiled egg and lentils to lunch.", **body}
    return client.post(instructions_url(pregnancy), data=body, content_type="application/json", **auth)


def test_a_clinician_sends_an_instruction_and_she_is_told(client, clinic):
    response = send(client, clinic.provider_auth, clinic.pregnancy)
    assert response.status_code == 201, response.content
    assert response.json()["category_display"] == "Diet note"
    assert Notification.objects.filter(
        recipient=clinic.patient.user,
        notification_type="instruction_received",
        related_object_id=response.json()["id"],
    ).exists()
    # A hospital administrator is not required to be a clinician.
    assert send(client, clinic.admin_auth, clinic.pregnancy).status_code == 403
    # But may read the history.
    assert client.get(instructions_url(clinic.pregnancy), **clinic.admin_auth).json()["count"] == 1


def test_validation_and_tenancy(client, clinic):
    assert send(client, clinic.provider_auth, clinic.pregnancy, category="chat").status_code == 400
    assert send(client, clinic.provider_auth, clinic.pregnancy, text="ok").status_code == 400
    assert send(client, clinic.provider_auth, clinic.pregnancy, text="x" * 2001).status_code == 400
    assert send(client, clinic.other_provider_auth, clinic.pregnancy).status_code == 404
    assert client.get(instructions_url(clinic.pregnancy), **clinic.other_auth).status_code == 404
    assert send(client, clinic.mother_auth, clinic.pregnancy).status_code == 403


def test_she_reads_withdrawn_ones_disappear_and_there_is_no_reply(client, clinic):
    first = send(client, clinic.provider_auth, clinic.pregnancy).json()
    second = send(
        client, clinic.provider_auth, clinic.pregnancy, category="care_advice", text="Rest on your left side."
    ).json()
    mine = client.get("/api/my-instructions/", **clinic.mother_auth).json()
    assert [i["id"] for i in mine["results"]] == [second["id"], first["id"]]
    assert client.get("/api/my-instructions/?unread=true", **clinic.mother_auth).json()["count"] == 2
    read = client.post(f"/api/my-instructions/{first['id']}/read/", **clinic.mother_auth)
    assert read.status_code == 200 and read.json()["read_at"]
    assert client.get("/api/my-instructions/?unread=true", **clinic.mother_auth).json()["count"] == 1
    # Another woman cannot see or mark hers.
    assert client.post(f"/api/my-instructions/{first['id']}/read/", **clinic.neighbour_auth).status_code == 404
    assert client.get("/api/my-instructions/", **clinic.neighbour_auth).json()["count"] == 0

    detail = f"{instructions_url(clinic.pregnancy)}{second['id']}/"
    assert client.delete(detail, **clinic.admin_auth).status_code == 403
    assert client.delete(detail, **clinic.provider_auth).status_code == 204
    assert PatientInstruction.objects.get(pk=second["id"]).is_active is False
    assert [i["id"] for i in client.get("/api/my-instructions/", **clinic.mother_auth).json()["results"]] == [
        first["id"]
    ]
    # Staff history keeps it.
    assert client.get(instructions_url(clinic.pregnancy), **clinic.nurse_auth).json()["count"] == 2
    # One-way on purpose: she cannot write back.
    reply = client.post(
        "/api/my-instructions/", data={"text": "ok"}, content_type="application/json", **clinic.mother_auth
    )
    assert reply.status_code == 405


def test_tips_are_seeded_sourced_and_follow_her_week(client, clinic):
    assert PregnancyTip.objects.filter(is_active=True).count() == len(TIPS)
    assert all(t.source_url.startswith("https://") and t.title_ur and t.body_ur for t in PregnancyTip.objects.all())
    body = client.get("/api/my-tips/", **clinic.mother_auth).json()
    assert body["week"] == 20  # enrolled_mother's LMP is 20 weeks ago
    titles = [t["title_en"] for t in body["tips"]]
    assert "Your baby's first movements" in titles and "Go to sleep on your side" not in titles
    week30 = [t["title_en"] for t in client.get("/api/my-tips/?week=30", **clinic.mother_auth).json()["tips"]]
    assert "Go to sleep on your side" in week30
    assert client.get("/api/my-tips/?week=99", **clinic.mother_auth).status_code == 400
    assert client.get("/api/my-tips/?week=abc", **clinic.mother_auth).status_code == 400
    assert client.get("/api/my-tips/", **clinic.nurse_auth).status_code == 403
