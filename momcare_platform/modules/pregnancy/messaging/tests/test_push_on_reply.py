"""A care-team reply pushes to her phone: fixed words, never the reply's text
(docs/design/2026-12-22-push-notifications-design.md). FCM is faked at the
HTTP layer (``core/notifications/tests/fcm_fake.py``, fixtures via this folder's conftest)."""

from __future__ import annotations

import json

import pytest

from momcare_platform.core.notifications.models import Notification

pytestmark = pytest.mark.django_db

SECRET = "zebra-purple-17"
TOKEN = "herPhone:APA91b" + "h" * 140


def _register(client, headers, token=TOKEN):
    response = client.post(
        "/api/my-push-devices/",
        data={"token": token, "platform": "android"},
        content_type="application/json",
        **headers,
    )
    assert response.status_code in (200, 201), response.content


def _reply(client, ward, text):
    return client.post(
        f"/api/patients/{ward.patient.pk}/messages/",
        data={"text": text},
        content_type="application/json",
        **ward.provider_auth,
    )


def test_a_reply_pushes_once_to_her_phone_without_the_text(client, ward, fcm):
    _register(client, ward.mother_auth)
    response = _reply(client, ward, f"Yes, mangoes are fine. {SECRET}")
    assert response.status_code == 201, response.content
    (sent,) = fcm.sends
    message = sent["message"]
    told = Notification.objects.get(notification_type="care_message_reply")
    assert message["token"] == TOKEN
    assert message["notification"] == {"title": "Your care team replied", "body": "Open MomCare to read it"}
    assert message["data"] == {"type": "care_message_reply", "route": "/messages", "notification_id": str(told.pk)}
    assert message["android"]["notification"]["channel_id"] == "care_messages"
    dumped = json.dumps(message)
    assert SECRET not in dumped and "mangoes" not in dumped
    assert ward.patient.user.first_name not in dumped and ward.provider.last_name not in dumped


def test_her_message_to_the_team_pushes_nothing(client, ward, fcm):
    _register(client, ward.mother_auth)
    sent = client.post(
        "/api/my-messages/", data={"text": "Hello there"}, content_type="application/json", **ward.mother_auth
    )
    assert sent.status_code == 201
    assert fcm.sends == []


def test_without_credentials_the_reply_still_works(client, ward, fcm_off):
    _register(client, ward.mother_auth)
    assert _reply(client, ward, "All fine.").status_code == 201
    assert Notification.objects.filter(notification_type="care_message_reply").count() == 1
    assert fcm_off.sends == [] and fcm_off.token_calls == []
