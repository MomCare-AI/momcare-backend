"""Care messaging (docs/design/2026-12-21-care-messaging-design.md).

API-level on real Postgres, nothing mocked but the clock where a test needs a
message past its 24-hour target.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.settings import api_settings

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.media.tests.fixtures import MOTHER_PASSWORD, enrolled_mother
from momcare_platform.core.ngo.tests.fixtures import MOTHER_PASSWORD as APP_MOTHER_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import PASSWORD as NGO_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import make_app_mother, make_ngo
from momcare_platform.core.notifications.models import EmailOutbox, Notification
from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.core.users.models import Role, User
from momcare_platform.core.users.tests.test_login_under_rls import _become_app_role
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import count_as, probe_role
from momcare_platform.modules.pregnancy.messaging import services
from momcare_platform.modules.pregnancy.messaging.models import CareMessage
from momcare_platform.modules.pregnancy.symptoms.models import SymptomReport
from momcare_platform.modules.pregnancy.transfers.tests.conftest import post as transfer_post
from momcare_platform.modules.pregnancy.transfers.tests.conftest import request_body

pytestmark = pytest.mark.django_db

MINE = "/api/my-messages/"
READ = "/api/my-messages/read/"
INBOX = "/api/care-messages/inbox/"
KPIS = "/api/patients/dashboard-kpis/"
HELLO = "Can I eat mangoes in the evening? Just wondering."
DANGER = "I have had severe headache and blurred vision since this morning"
CRISIS = "I feel like I want to die"
SECRET = "zebra-purple-17"  # a marker that must never leave the message table


def conversation(patient) -> str:
    return f"/api/patients/{patient.pk}/messages/"


def handled_url(patient) -> str:
    return f"/api/patients/{patient.pk}/messages/handled/"


def send(client, headers, text=HELLO, **extra):
    return client.post(MINE, data={"text": text, **extra}, content_type="application/json", **headers)


def post(client, url, headers, body=None):
    return client.post(url, data=body or {}, content_type="application/json", **headers)


def switch_off(org, key="care_messages"):
    ModuleRegistry.objects.update_or_create(
        organization=org, module_key=key, defaults={"display_name": key, "is_active": False, "reason": "test"}
    )


def login(client, email, password):
    response = client.post(
        "/api/auth/login/", data={"email": email, "password": password}, content_type="application/json"
    )
    assert response.status_code == 200, response.content
    return {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}


def _past_clock(hours: float):
    then = timezone.now() - timedelta(hours=hours)
    return patch.object(services, "timezone", SimpleNamespace(now=lambda: then))


# ── Her side: sending, owning, telling ───────────────────────────────────────


def test_her_message_is_stored_owned_by_her_doctor_and_due_in_24_hours(client, ward):
    before = timezone.now()
    response = send(client, ward.mother_auth)
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["sync_status"] == "created" and body["show"] is None and body["help"] is None
    assert "SOS" in body["notice"]
    assert body["message"]["from"] == "you" and body["message"]["text"] == HELLO
    assert body["message"]["answered"] is False
    assert "urgent" not in body["message"]  # never shown to her

    message = CareMessage.objects.get()
    assert message.direction == "from_patient" and not message.urgent
    expected = before + timedelta(hours=24)
    assert message.due_at is not None and abs((message.due_at - expected).total_seconds()) < 60
    task = ClinicalTask.objects.get(source="message")
    assert task.assigned_to == ward.provider.staff  # no care manager on her pregnancy
    assert task.status == "open" and task.due_at == message.due_at and message.task == task
    assert HELLO not in task.title and HELLO not in task.detail
    told = Notification.objects.get(notification_type="care_message_received")
    assert told.recipient == ward.provider and str(told.related_object_id) == str(ward.patient.pk)
    assert HELLO not in told.message


def test_her_care_manager_owns_it_before_her_doctor(client, ward):
    ward.pregnancy.care_manager = ward.care_manager.staff
    ward.pregnancy.save(update_fields=["care_manager", "updated_at"])
    send(client, ward.mother_auth)
    assert ClinicalTask.objects.get(source="message").assigned_to == ward.care_manager.staff


def test_without_a_care_team_it_is_unassigned_and_the_admins_hear(client, ward):
    ward.pregnancy.provider = None
    ward.pregnancy.save(update_fields=["provider", "updated_at"])
    send(client, ward.mother_auth)
    assert ClinicalTask.objects.get(source="message").assigned_to is None
    told = Notification.objects.filter(notification_type="care_message_received")
    assert set(told.values_list("recipient", flat=True)) == {ward.a.admin.pk}


def test_her_second_message_joins_the_same_open_task(client, ward):
    send(client, ward.mother_auth)
    send(client, ward.mother_auth, "And bananas?")
    assert ClinicalTask.objects.filter(source="message").count() == 1
    assert CareMessage.objects.filter(task__isnull=False).values("task").distinct().count() == 1


def test_a_danger_sign_is_urgent_the_team_is_told_and_no_alert_is_raised(client, ward):
    ward.pregnancy.nurse = ward.nurse.staff
    ward.pregnancy.save(update_fields=["nurse", "updated_at"])
    alerts = Alert.objects.count()
    response = send(client, ward.mother_auth, DANGER)
    assert response.status_code == 201
    body = response.json()
    assert body["show"] == "danger_sign"
    codes = {row["code"] for row in body["danger_signs"]}
    assert codes == {"severe_headache_blurred_vision"}
    assert all({"code", "label", "severity"} == set(row) for row in body["danger_signs"])
    assert "danger-sign check" in body["notice"] and "SOS" in body["notice"]
    message = CareMessage.objects.get()
    assert message.urgent and message.urgent_reason == "danger_sign"
    assert set(message.danger_codes) == codes
    assert ClinicalTask.objects.get(source="message").priority == "urgent"
    urgent = Notification.objects.filter(notification_type="care_message_urgent")
    assert set(urgent.values_list("recipient", flat=True)) == {ward.provider.pk, ward.nurse.pk}
    assert all(DANGER not in n.message and "blurred vision since" not in n.message for n in urgent)
    # The ladder comes only from her danger-sign report or SOS.
    assert Alert.objects.count() == alerts
    assert not SymptomReport.objects.exists()


def test_self_harm_words_show_the_crisis_card_and_are_urgent(client, ward):
    response = send(client, ward.mother_auth, CRISIS)
    assert response.status_code == 201
    body = response.json()
    assert body["show"] == "crisis"
    assert set(body["help"]) == {"helplines", "hospital"}
    assert body["help"]["hospital"]["name"] == ward.a.org.name
    message = CareMessage.objects.get()
    assert message.urgent and message.urgent_reason == "self_harm"
    urgent = Notification.objects.get(notification_type="care_message_urgent")
    assert "die" not in urgent.message and "harm" not in urgent.message
    assert not Alert.objects.filter(source="mental_health").exists()


def test_status_text_says_use_sos_and_counts_her_allowance(client, ward):
    body = client.get(MINE, **ward.mother_auth).json()
    state = body["status"]
    assert state["enabled"] is True and state["can_send"] is True
    assert "For anything urgent use SOS" in state["urgent_notice"]
    assert state["reply_target_hours"] == 24 and state["daily_limit"] == 20
    assert state["messages_left_today"] == 20 and state["max_length"] == 1000
    send(client, ward.mother_auth)
    assert client.get(MINE, **ward.mother_auth).json()["status"]["messages_left_today"] == 19
    urdu = client.get(MINE, {"language": "ur"}, **ward.mother_auth).json()["status"]["urgent_notice"]
    assert "SOS" in urdu and urdu != state["urgent_notice"]


def test_text_length_is_checked(client, ward):
    assert send(client, ward.mother_auth, "").status_code == 400
    assert send(client, ward.mother_auth, "x" * 1001).status_code == 400
    assert send(client, ward.mother_auth, "hi", extra="no").status_code == 400
    assert send(client, ward.mother_auth, "x" * 1000).status_code == 201


# ── Replay and allowance ─────────────────────────────────────────────────────


def test_a_replayed_client_id_answers_the_stored_message_and_counts_once(client, ward):
    client_id = str(uuid.uuid4())
    first = send(client, ward.mother_auth, DANGER, client_id=client_id)
    again = send(client, ward.mother_auth, DANGER, client_id=client_id)
    assert first.status_code == 201 and again.status_code == 200
    assert again.json()["sync_status"] == "duplicate"
    assert again.json()["message"]["id"] == first.json()["message"]["id"]
    assert again.json()["show"] == "danger_sign"  # the card again, nothing sent again
    assert CareMessage.objects.count() == 1
    assert Notification.objects.filter(notification_type="care_message_urgent").count() == 1
    assert client.get(MINE, **ward.mother_auth).json()["status"]["messages_left_today"] == 19


def test_the_sixth_message_in_a_minute_is_429_and_not_stored(client, ward):
    for _ in range(5):
        assert send(client, ward.mother_auth).status_code == 201
    assert send(client, ward.mother_auth).status_code == 429
    assert CareMessage.objects.count() == 5


def test_the_twenty_first_message_in_a_day_is_429(client, ward, settings):
    settings.REST_FRAMEWORK = {
        **settings.REST_FRAMEWORK,
        "DEFAULT_THROTTLE_RATES": {
            **settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"],
            "care_messages_burst": "1000/min",
        },
    }
    assert api_settings.DEFAULT_THROTTLE_RATES["care_messages_burst"] == "1000/min"
    for number in range(20):
        assert send(client, ward.mother_auth).status_code == 201, number
    assert send(client, ward.mother_auth).status_code == 429
    # A refused (invalid) message never used her day either.
    assert CareMessage.objects.count() == 20


def test_an_invalid_message_does_not_use_her_allowance(client, ward):
    for _ in range(6):
        assert send(client, ward.mother_auth, "").status_code == 400
    assert client.get(MINE, **ward.mother_auth).json()["status"]["messages_left_today"] == 20


# ── Who may write and read ───────────────────────────────────────────────────


def test_before_enrolment_she_is_refused(client, db, settings):
    make_app_mother("early@app.test")
    headers = login(client, "early@app.test", APP_MOTHER_PASSWORD)
    for listed in ([], ["care_messages"]):
        settings.MOMCARE_APP_FEATURES_ENABLED = listed
        for response in (client.get(MINE, **headers), send(client, headers), post(client, READ, headers)):
            assert response.status_code == 403
            assert response.json()["code"] == "enrolment_required"


def test_after_discharge_she_reads_her_history_but_cannot_send(client, ward):
    send(client, ward.mother_auth)
    Pregnancy.objects.filter(pk=ward.pregnancy.pk).update(status=Pregnancy.STATUS_DELIVERED)
    listed = client.get(MINE, **ward.mother_auth)
    assert listed.status_code == 200 and listed.json()["count"] == 1
    assert listed.json()["status"]["can_send"] is False
    refused = send(client, ward.mother_auth)
    assert refused.status_code == 403 and refused.json()["code"] == "enrolment_required"
    # Her care team can still answer what she sent.
    assert post(client, conversation(ward.patient), ward.provider_auth, {"text": "Call us."}).status_code == 201


def test_switched_off_answers_403_everywhere_and_kpis_are_null(client, ward):
    send(client, ward.mother_auth)
    switch_off(ward.a.org)
    for response in (
        client.get(MINE, **ward.mother_auth),
        send(client, ward.mother_auth),
        client.get(INBOX, **ward.provider_auth),
        client.get(conversation(ward.patient), **ward.provider_auth),
        post(client, conversation(ward.patient), ward.provider_auth, {"text": "x"}),
    ):
        assert response.status_code == 403
        assert response.json()["code"] == "feature_disabled"
    kpis = client.get(KPIS, **ward.admin_auth).json()
    assert kpis["care_messages_open"] is None and kpis["care_messages_overdue"] is None
    assert kpis["care_messages_urgent"] is None
    # Hospital B is untouched.
    assert client.get(MINE, **ward.other_mother_auth).status_code == 200
    # Her open message stays owned in the task inbox.
    assert ClinicalTask.objects.get(source="message").status == "open"


def test_staff_endpoints_refuse_patients_ngo_family_and_platform_accounts(client, ward):
    send(client, ward.mother_auth)
    User.objects.create_user(
        email="root@msg.test",
        password=DEFAULT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
        is_superuser=True,
        is_staff=True,
    )
    User.objects.create_user(
        email="brother@family.test",
        password=DEFAULT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_FAMILY_MEMBER),
        is_email_verified=True,
    )
    ngo = make_ngo()
    callers = [
        ward.mother_auth,
        login(client, "root@msg.test", DEFAULT_PASSWORD),
        login(client, "brother@family.test", DEFAULT_PASSWORD),
        login(client, ngo.admin.email, NGO_PASSWORD),
    ]
    for headers in callers:
        assert client.get(INBOX, **headers).status_code == 403
        assert client.get(conversation(ward.patient), **headers).status_code == 403
        assert post(client, conversation(ward.patient), headers, {"text": "x"}).status_code == 403
        assert post(client, handled_url(ward.patient), headers).status_code == 403
    # Staff never use her endpoints.
    for headers in (ward.provider_auth, ward.admin_auth):
        assert client.get(MINE, **headers).status_code == 403
        assert send(client, headers).status_code == 403


def test_another_hospital_sees_nothing_and_gets_404(client, ward):
    send(client, ward.mother_auth)
    for headers in (ward.other_auth, ward.other_provider_auth):
        assert client.get(INBOX, **headers).json()["count"] == 0
        assert client.get(conversation(ward.patient), **headers).status_code == 404
        assert post(client, conversation(ward.patient), headers, {"text": "x"}).status_code == 404
        assert post(client, handled_url(ward.patient), headers).status_code == 404
        assert client.get(KPIS, **headers).json()["care_messages_open"] == 0
    # Another mother, same hospital: only her own conversation.
    assert client.get(MINE, **ward.neighbour_auth).json()["count"] == 0
    assert client.get(MINE, **ward.other_mother_auth).json()["count"] == 0


def test_branch_reach(client, ward):
    send(client, ward.mother_auth)
    # Her branch, her doctor, the hospital admin: in.
    for headers in (ward.admin_auth, ward.provider_auth, ward.cm_auth, ward.nurse_auth):
        assert client.get(INBOX, **headers).json()["count"] == 1, headers
        assert client.get(conversation(ward.patient), **headers).status_code == 200
    # A nurse of another branch: out.
    assert client.get(INBOX, **ward.east_auth).json()["count"] == 0
    assert client.get(conversation(ward.patient), **ward.east_auth).status_code == 404
    # ...until her message task is hers.
    ClinicalTask.objects.filter(source="message").update(assigned_to=ward.east_nurse.staff)
    assert client.get(INBOX, **ward.east_auth).json()["count"] == 1
    assert client.get(conversation(ward.patient), **ward.east_auth).status_code == 200
    # A location filter outside one's branches is refused.
    refused = client.get(INBOX, {"location": str(ward.main.pk)}, **ward.east_auth)
    assert refused.status_code == 400
    assert client.get(INBOX, {"location": str(ward.main.pk)}, **ward.provider_auth).json()["count"] == 1
    assert client.get(INBOX, {"location": str(ward.east.pk)}, **ward.admin_auth).json()["count"] == 0


# ── Staff: inbox, conversation, reply, handled ───────────────────────────────


def test_the_inbox_puts_urgent_first_then_overdue_then_the_oldest_due(client, ward):
    third = enrolled_mother(ward.a.org, "third@clinic.test", first_name="Zara")
    third_auth = login(client, "third@clinic.test", MOTHER_PASSWORD)
    with _past_clock(30):
        send(client, ward.neighbour_auth, "Overdue question")  # due 6 hours ago
    send(client, third_auth, "A fresh question")
    send(client, ward.mother_auth, DANGER)
    rows = client.get(INBOX, **ward.admin_auth).json()["results"]
    assert [r["patient"]["id"] for r in rows] == [str(ward.patient.pk), str(ward.neighbour.pk), str(third.pk)]
    urgent, overdue, fresh = rows
    assert urgent["urgent_count"] == 1 and urgent["last_message"]["urgent"] is True
    assert overdue["overdue"] is True and overdue["overdue_count"] == 1
    assert fresh["overdue"] is False and fresh["owner"] is None and fresh["task_id"]
    assert urgent["owner"]["staff_id"] == str(ward.provider.staff.pk)
    assert urgent["patient"]["location"]["id"] == str(ward.main.pk)

    only_overdue = client.get(INBOX, {"status": "overdue"}, **ward.admin_auth).json()["results"]
    assert [r["patient"]["id"] for r in only_overdue] == [str(ward.neighbour.pk)]
    only_urgent = client.get(INBOX, {"status": "urgent"}, **ward.admin_auth).json()["results"]
    assert [r["patient"]["id"] for r in only_urgent] == [str(ward.patient.pk)]
    assert client.get(INBOX, {"status": "handled"}, **ward.admin_auth).json()["count"] == 0
    assert client.get(INBOX, {"status": "nonsense"}, **ward.admin_auth).status_code == 400

    kpis = client.get(KPIS, **ward.admin_auth).json()
    assert kpis["care_messages_open"] == 3 and kpis["care_messages_overdue"] == 1
    assert kpis["care_messages_urgent"] == 1


def test_inbox_rows_name_the_danger_signs_and_self_harm_never_her_words(client, ward):
    send(client, ward.mother_auth, DANGER)
    send(client, ward.mother_auth, "Just a question about my diet")
    rows = {r["patient"]["id"]: r for r in client.get(INBOX, **ward.admin_auth).json()["results"]}
    mine = rows[str(ward.patient.pk)]
    # The latest message is the plain one; the open danger sign still shows on the row.
    assert mine["last_message"]["urgent"] is False
    assert mine["last_message"]["urgent_reason"] is None and mine["last_message"]["danger_signs"] == []
    assert [s["code"] for s in mine["open_danger_signs"]] == ["severe_headache_blurred_vision"]
    assert set(mine["open_danger_signs"][0]) == {"code", "label", "severity"}
    assert mine["has_open_self_harm"] is False

    send(client, ward.neighbour_auth, CRISIS)
    rows = {r["patient"]["id"]: r for r in client.get(INBOX, **ward.admin_auth).json()["results"]}
    hers = rows[str(ward.neighbour.pk)]
    assert hers["has_open_self_harm"] is True
    assert hers["last_message"]["urgent_reason"] == "self_harm"
    assert hers["last_message"]["danger_signs"] == [] and hers["open_danger_signs"] == []
    assert client.get(KPIS, **ward.admin_auth).json()["care_messages_urgent"] == 2

    # Answered: nothing open, so nothing flagged.
    post(client, conversation(ward.neighbour), ward.admin_auth, {"text": "We are calling you now"})
    handled = client.get(INBOX, {"status": "handled"}, **ward.admin_auth).json()["results"]
    assert handled[0]["has_open_self_harm"] is False and handled[0]["open_danger_signs"] == []
    assert client.get(KPIS, **ward.admin_auth).json()["care_messages_urgent"] == 1


def test_the_thread_names_her_phone_and_whether_she_has_the_app(client, ward):
    send(client, ward.mother_auth)
    body = client.get(conversation(ward.patient), **ward.provider_auth).json()
    detail = client.get(f"/api/patients/{ward.patient.pk}/", **ward.provider_auth).json()
    assert body["patient"]["has_app_account"] is True == detail["has_app_account"]
    assert body["patient"]["phone"] == (detail["phone"] or None)


def test_a_reply_answers_her_closes_the_task_and_tells_her_without_the_text(client, ward):
    send(client, ward.mother_auth)
    send(client, ward.mother_auth, "And bananas?")
    reply_text = f"Yes, both are fine in moderation. {SECRET}"
    response = post(client, conversation(ward.patient), ward.provider_auth, {"text": reply_text})
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["handled"] == 2
    assert body["message"]["direction"] == "from_team" and body["message"]["author"]["role"] == "provider"
    assert CareMessage.objects.filter(direction="from_patient", handled_how="reply").count() == 2
    task = ClinicalTask.objects.get(source="message")
    assert task.status == "done" and task.completed_by == ward.provider
    told = Notification.objects.get(notification_type="care_message_reply")
    assert told.recipient == ward.patient.user
    assert SECRET not in told.message and "fine in moderation" not in told.message
    assert told.target_kind == "care_message"

    mine = client.get(MINE, **ward.mother_auth).json()
    assert mine["status"]["unread"] == 1
    newest = mine["results"][0]
    assert newest["from"] == "care_team" and newest["text"] == reply_text and newest["read_at"] is None
    assert newest["author"] == {"name": ward.provider.get_full_name(), "role_label": "Doctor"}
    assert all(r["answered"] for r in mine["results"] if r["from"] == "you")
    assert post(client, READ, ward.mother_auth).json() == {"marked": 1}
    assert client.get(MINE, **ward.mother_auth).json()["status"]["unread"] == 0
    assert post(client, READ, ward.mother_auth).json() == {"marked": 0}

    conversation_body = client.get(conversation(ward.patient), **ward.provider_auth).json()
    assert conversation_body["count"] == 3 and conversation_body["open_count"] == 0
    assert conversation_body["task_id"] is None
    assert client.get(INBOX, **ward.provider_auth).json()["count"] == 0
    assert client.get(INBOX, {"status": "handled"}, **ward.provider_auth).json()["count"] == 1
    # Her next message opens a new task.
    send(client, ward.mother_auth, "Thank you")
    assert ClinicalTask.objects.filter(source="message", status="open").count() == 1


def test_handled_without_a_reply(client, ward):
    assert post(client, handled_url(ward.patient), ward.provider_auth).status_code == 409
    send(client, ward.mother_auth)
    response = post(client, handled_url(ward.patient), ward.nurse_auth, {"note": "Called her; all fine."})
    assert response.status_code == 200 and response.json() == {"handled": 1}
    message = CareMessage.objects.get()
    assert message.handled_how == "marked" and message.handled_by == ward.nurse
    assert message.handled_note == "Called her; all fine."
    assert ClinicalTask.objects.get(source="message").status == "done"
    conflict = post(client, handled_url(ward.patient), ward.nurse_auth)
    assert conflict.status_code == 409 and conflict.json()["code"] == "nothing_open"
    # Her app says answered, never the staff note.
    mine = client.get(MINE, **ward.mother_auth).json()["results"][0]
    assert mine["answered"] is True and "Called her" not in json.dumps(mine)


def test_completing_the_task_in_the_task_inbox_handles_her_messages(client, ward):
    send(client, ward.mother_auth)
    task = ClinicalTask.objects.get(source="message")
    cancel = post(client, f"/api/tasks/{task.pk}/cancel/", ward.provider_auth, {"reason": "noise"})
    assert cancel.status_code == 409 and cancel.json()["code"] == "message_task"
    done = post(client, f"/api/tasks/{task.pk}/complete/", ward.provider_auth, {"note": "Phoned."})
    assert done.status_code == 200, done.content
    message = CareMessage.objects.get()
    assert message.handled_how == "task_completed" and message.handled_by == ward.provider


def test_staff_reply_length_is_checked(client, ward):
    assert post(client, conversation(ward.patient), ward.provider_auth, {"text": ""}).status_code == 400
    assert post(client, conversation(ward.patient), ward.provider_auth, {"text": "x" * 1001}).status_code == 400


# ── No text anywhere else ────────────────────────────────────────────────────


def test_no_message_text_in_notifications_emails_or_logs(client, ward, caplog, settings):
    settings.MOMCARE_ALERT_EMAILS_ENABLED = True
    caplog.set_level(logging.DEBUG)
    send(client, ward.mother_auth, f"Routine question {SECRET}")
    send(client, ward.mother_auth, f"severe headache {SECRET}")
    send(client, ward.mother_auth, f"I want to die {SECRET}")
    post(client, conversation(ward.patient), ward.provider_auth, {"text": f"Coming to see you {SECRET}"})
    post(client, handled_url(ward.patient), ward.provider_auth, {"note": SECRET})
    send(client, ward.mother_auth, f"again {SECRET}")
    post(client, handled_url(ward.patient), ward.provider_auth, {"note": f"note {SECRET}"})
    assert Notification.objects.filter(notification_type__startswith="care_message").count() >= 4
    assert not Notification.objects.filter(message__contains=SECRET).exists()
    assert not EmailOutbox.objects.filter(subject__contains=SECRET).exists()
    assert not EmailOutbox.objects.filter(body__contains=SECRET).exists()
    assert not ClinicalTask.objects.filter(title__contains=SECRET).exists()
    assert not ClinicalTask.objects.filter(detail__contains=SECRET).exists()
    assert SECRET not in caplog.text


# ── Tenancy in the database ──────────────────────────────────────────────────


def test_rls_keeps_each_hospitals_messages_its_own(client, ward):
    send(client, ward.mother_auth)
    send(client, ward.other_mother_auth)
    ngo = make_ngo()
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        table = "messaging_caremessage"
        assert count_as(cursor, role, table) == 0  # no tenant: nothing
        assert count_as(cursor, role, table, org=ward.a.org.pk) == 1
        assert count_as(cursor, role, table, org=ward.b.org.pk) == 1
        assert count_as(cursor, role, table, ngo=ngo.ngo.pk) == 0


def test_the_whole_flow_works_under_the_restricted_role(client, ward):
    def fresh():
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.current_org_id', '', true)")

    _become_app_role()
    fresh()
    mother = login(client, "mother@clinic.test", MOTHER_PASSWORD)
    fresh()
    provider = login(client, ward.provider.email, DEFAULT_PASSWORD)
    fresh()
    other = login(client, ward.b.admin.email, DEFAULT_PASSWORD)
    fresh()
    assert send(client, mother, DANGER).status_code == 201
    fresh()
    assert client.get(INBOX, **provider).json()["count"] == 1
    fresh()
    assert post(client, conversation(ward.patient), provider, {"text": "Coming now."}).status_code == 201
    fresh()
    assert client.get(MINE, **mother).json()["count"] == 2
    fresh()
    assert client.get(conversation(ward.patient), **other).status_code == 404


# ── Append-only ──────────────────────────────────────────────────────────────


def _refused(sql, params):
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql, params)


def test_a_message_is_never_edited_or_deleted(client, ward):
    send(client, ward.mother_auth)
    message = CareMessage.objects.get()
    _refused("UPDATE messaging_caremessage SET text = 'changed' WHERE id = %s", [message.pk])
    _refused(
        "UPDATE messaging_caremessage SET urgent = true, urgent_reason = 'danger_sign' WHERE id = %s", [message.pk]
    )
    _refused("DELETE FROM messaging_caremessage WHERE id = %s", [message.pk])
    post(client, handled_url(ward.patient), ward.provider_auth)
    _refused("UPDATE messaging_caremessage SET handled_how = 'reply' WHERE id = %s", [message.pk])
    _refused("UPDATE messaging_caremessage SET handled_at = NULL, handled_how = '' WHERE id = %s", [message.pk])
    message.refresh_from_db()
    assert message.text == HELLO and message.handled_how == "marked"


def test_a_read_stamp_is_set_once(client, ward):
    post(client, conversation(ward.patient), ward.provider_auth, {"text": "Hello"})
    post(client, READ, ward.mother_auth)
    message = CareMessage.objects.get()
    _refused("UPDATE messaging_caremessage SET read_by_patient_at = NULL WHERE id = %s", [message.pk])


# ── Transfer and her data ────────────────────────────────────────────────────


def test_a_transfer_keeps_the_conversation_with_the_sender_and_closes_it(client, world):
    assert send(client, world.mother_auth).status_code == 201
    requested = transfer_post(client, "/api/patient-transfers/", world.sender_auth, request_body(world))
    assert requested.status_code == 201
    accepted = transfer_post(
        client,
        f"/api/patient-transfers/{requested.json()['id']}/accept/",
        world.receiver_auth,
        {"location": str(world.r_branch.id)},
    )
    assert accepted.status_code == 200, accepted.content
    message = CareMessage.objects.get()
    assert message.organization_id == world.sender.org.id
    assert message.handled_how == "transferred" and message.handled_by is None
    assert ClinicalTask.objects.get(source="message").status == "cancelled"
    # The sender no longer reaches her; the receiver starts a new conversation.
    assert client.get(conversation(world.patient), **world.sender_auth).status_code == 404
    assert client.get(INBOX, **world.receiver_auth).json()["count"] == 0
    assert client.get(conversation(world.patient), **world.receiver_auth).json()["count"] == 0
    mother = login(client, "mother@sender.test", MOTHER_PASSWORD)
    assert client.get(MINE, **mother).json()["count"] == 0


def test_her_data_export_holds_her_messages(client, ward):
    send(client, ward.mother_auth, "Question for the export")
    post(client, conversation(ward.patient), ward.provider_auth, {"text": "Answer for the export"})
    send(client, ward.neighbour_auth, "Not hers")
    response = post(client, "/api/my-data-export/", ward.mother_auth)
    assert response.status_code == 202, response.content
    assert response.json()["sections"]["care_messages"] == 2
    url = response.json()["download"]["url"].replace("http://testserver", "")
    data = json.loads(b"".join(client.get(url).streaming_content))
    rows = data["care_messages"]
    assert [r["text"] for r in rows] == ["Question for the export", "Answer for the export"]
    assert rows[0]["from"] == "you" and rows[0]["answered"] is True
    assert rows[1]["from"] == "care_team" and rows[1]["author"] == ward.provider.get_full_name()
    assert "Not hers" not in json.dumps(data)
    assert "urgent" not in rows[0] and "handled_note" not in rows[0]


# ── Query counts ─────────────────────────────────────────────────────────────


def _selects(client, url, headers, params=None) -> int:
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(url, params or {}, **headers)
        assert response.status_code == 200, response.content
    return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT"))


def test_inbox_conversation_and_kpis_cost_a_fixed_number_of_queries(client, ward):
    send(client, ward.mother_auth, DANGER)
    # One answered message first: a page with a "handled by" prefetches it.
    post(client, conversation(ward.patient), ward.provider_auth, {"text": "Answer"})
    send(client, ward.mother_auth)
    send(client, ward.neighbour_auth)
    _selects(client, INBOX, ward.provider_auth)
    inbox = _selects(client, INBOX, ward.provider_auth)
    mine = _selects(client, MINE, ward.mother_auth)
    thread = _selects(client, conversation(ward.patient), ward.provider_auth)
    kpis = _selects(client, KPIS, ward.provider_auth)
    for number in range(3):
        extra = enrolled_mother(ward.a.org, f"more{number}@clinic.test", first_name=f"More{number}")
        send(client, login(client, f"more{number}@clinic.test", MOTHER_PASSWORD), DANGER if number else CRISIS)
        assert extra.location_id == ward.main.pk
    for _ in range(3):
        send(client, ward.mother_auth, "Another")
        post(client, conversation(ward.patient), ward.provider_auth, {"text": "Answer"})
    assert _selects(client, INBOX, ward.provider_auth) == inbox
    assert _selects(client, MINE, ward.mother_auth) == mine
    assert _selects(client, conversation(ward.patient), ward.provider_auth) == thread
    assert _selects(client, KPIS, ward.provider_auth) == kpis
