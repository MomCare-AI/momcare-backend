"""Push notifications (docs/design/2026-12-22-push-notifications-design.md).

Registration API, session revocation, and the push channel with FCM faked at
the HTTP layer (``fcm_fake``): nothing leaves the machine."""

from __future__ import annotations

import json
import logging

import pytest
from django.conf import settings

from momcare_platform.core.notifications import push
from momcare_platform.core.notifications.channels import IN_APP, PUSH, notify
from momcare_platform.core.notifications.models import Notification, NotificationPreference, PushDevice
from momcare_platform.core.notifications.tests.fcm_fake import ACCESS_TOKEN, UNREGISTERED
from momcare_platform.core.users import sessions as auth_sessions
from momcare_platform.core.users.models import AuthSession, Role, User

pytestmark = pytest.mark.django_db

URL = "/api/my-push-devices/"
PASSWORD = "MotherPass!2026"
TOKEN_A = "fcmTokenA:APA91b" + "a" * 140
TOKEN_B = "fcmTokenB:APA91b" + "b" * 140
SECRET = "zebra-purple-17"  # a notification text marker that must never reach FCM


def make_app_user(email, role=settings.ROLE_PATIENT, language="en"):
    return User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name="Amina",
        last_name="Push",
        role=Role.objects.get(code=role),
        is_email_verified=True,
        language=language,
    )


def register(client, headers, token=TOKEN_A, platform="android", **extra):
    return client.post(
        URL, data={"token": token, "platform": platform, **extra}, content_type="application/json", **headers
    )


def unregister(client, headers, token=TOKEN_A):
    return client.delete(URL, data={"token": token}, content_type="application/json", **headers)


@pytest.fixture
def her(auth):
    user = make_app_user("push-mother@app.test")
    return user, auth(user.email, PASSWORD)


def reply_notice(user, text="Your care team sent you a message."):
    return notify(
        [user],
        notification_type=Notification.TYPE_CARE_MESSAGE_REPLY,
        text=text,
        target_kind=Notification.TARGET_CARE_MESSAGE,
        target_id=user.pk,
        channels=(IN_APP, PUSH),
    )


# ── Registration ─────────────────────────────────────────────────────────────


def test_register_is_an_idempotent_upsert_and_never_returns_the_token(client, her):
    user, headers = her
    first = register(client, headers, app_version="1.4.0")
    assert first.status_code == 201, first.content
    body = first.json()
    assert set(body) == {"id", "platform", "app_version", "is_active", "last_seen_at", "created_at"}
    assert TOKEN_A not in json.dumps(body)
    again = register(client, headers, platform="android", app_version="1.4.1")
    assert again.status_code == 200 and again.json()["id"] == body["id"]
    device = PushDevice.objects.get()
    assert device.user == user and device.app_version == "1.4.1" and device.is_active
    # Linked to the sign-in that registered it.
    assert device.session is not None and device.session.user == user


def test_register_validates(client, her):
    _, headers = her
    assert register(client, headers, token="").status_code == 400
    assert register(client, headers, token="has spaces in it").status_code == 400
    assert register(client, headers, token="x" * 513).status_code == 400
    assert register(client, headers, platform="windows").status_code == 400
    assert register(client, headers, app_version="9" * 51).status_code == 400
    assert not PushDevice.objects.exists()


def test_a_token_registered_by_another_account_moves_to_it(client, auth, her):
    first_user, first_headers = her
    assert register(client, first_headers).status_code == 201
    sister = make_app_user("push-sister@app.test")
    moved = register(client, auth(sister.email, PASSWORD))
    assert moved.status_code == 200
    device = PushDevice.objects.get()
    assert device.user == sister and device.is_active
    assert not PushDevice.objects.filter(user=first_user).exists()


def test_delete_deactivates_only_her_own_device(client, auth, her):
    user, headers = her
    register(client, headers)
    other = make_app_user("push-other@app.test")
    other_headers = auth(other.email, PASSWORD)
    register(client, other_headers, token=TOKEN_B)
    # Her DELETE of somebody else's token changes nothing and says nothing.
    assert unregister(client, headers, token=TOKEN_B).status_code == 204
    assert PushDevice.objects.get(token=TOKEN_B).is_active
    assert unregister(client, headers).status_code == 204
    device = PushDevice.objects.get(token=TOKEN_A)
    assert not device.is_active and device.deactivated_at is not None
    assert unregister(client, headers).status_code == 204  # idempotent
    assert client.delete(URL, data={}, content_type="application/json", **headers).status_code == 400
    # Registering again turns it back on.
    assert register(client, headers).status_code == 200
    assert PushDevice.objects.get(token=TOKEN_A).is_active


def test_family_member_may_register(client, auth):
    family = make_app_user("push-family@app.test", role=settings.ROLE_FAMILY_MEMBER)
    assert register(client, auth(family.email, PASSWORD)).status_code == 201


def test_staff_and_anonymous_are_refused(client, auth, make_hospital, make_staff):
    hospital = make_hospital("Push Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, email="push-nurse@hospital.test")
    assert register(client, auth(nurse.email)).status_code == 403
    assert register(client, auth(hospital.admin.email)).status_code == 403
    assert unregister(client, auth(nurse.email)).status_code == 403
    assert register(client, {}).status_code == 401
    assert not PushDevice.objects.exists()


def test_registration_is_throttled_per_account(client, her):
    _, headers = her
    for _ in range(30):  # DJANGO_THROTTLE_PUSH_DEVICES default: 30/hour
        assert register(client, headers).status_code in (200, 201)
    assert register(client, headers).status_code == 429


# ── Sessions ─────────────────────────────────────────────────────────────────


def test_revoking_every_session_deactivates_her_devices(client, her):
    user, headers = her
    register(client, headers)
    # One registered before sessions were linked (no session) goes too.
    PushDevice.objects.create(user=user, token=TOKEN_B, platform="ios")
    auth_sessions.revoke_all(user, AuthSession.REVOKED_PASSWORD)
    assert not PushDevice.objects.filter(user=user, is_active=True).exists()


def test_end_all_deactivates_her_devices(client, her):
    user, headers = her
    register(client, headers)
    auth_sessions.end_all(user, AuthSession.REVOKED_ACCOUNT_SUSPENDED)
    assert not PushDevice.objects.get().is_active


def test_logout_stops_that_phones_pushes(client, her):
    user, headers = her
    register(client, headers)
    response = client.post("/api/auth/logout/", data={}, content_type="application/json", **headers)
    assert response.status_code == 200
    assert not PushDevice.objects.get().is_active


def test_logout_with_push_token_stops_that_device(client, auth, her):
    user, headers = her
    register(client, headers)
    # A second sign-in on the same phone (its token re-registered there).
    second = auth(user.email, PASSWORD)
    register(client, second)
    response = client.post(
        "/api/auth/logout/", data={"push_token": TOKEN_A}, content_type="application/json", **second
    )
    assert response.status_code == 200
    assert not PushDevice.objects.get().is_active


def test_signing_out_other_devices_keeps_this_phone(client, auth, her):
    user, headers = her
    register(client, headers)
    other_phone = auth(user.email, PASSWORD)
    register(client, other_phone, token=TOKEN_B)
    response = client.post(
        "/api/auth/sessions/revoke-all/", data={"keep_current": True}, content_type="application/json", **headers
    )
    assert response.status_code == 200, response.content
    assert PushDevice.objects.get(token=TOKEN_A).is_active
    assert not PushDevice.objects.get(token=TOKEN_B).is_active


# ── The push channel ─────────────────────────────────────────────────────────


def test_without_credentials_nothing_is_sent_and_nothing_fails(client, her, fcm_off, caplog):
    user, headers = her
    register(client, headers)
    with caplog.at_level(logging.INFO, logger="momcare_platform.core.notifications.push"):
        message = reply_notice(user)
        reply_notice(user)
    assert message.results[PUSH] == []
    assert Notification.objects.filter(recipient=user).count() == 2  # in-app unchanged
    assert fcm_off.sends == [] and fcm_off.token_calls == [] and fcm_off.other_calls == []
    off_lines = [r for r in caplog.records if "Push notifications are off" in r.getMessage()]
    assert len(off_lines) == 1 and off_lines[0].levelno == logging.INFO
    # The worker form says the same and does not raise either.
    assert push.send_notification_push(message.results[IN_APP][0].pk) == {"sent": 0, "failed": 0, "unregistered": 0}


def test_a_reply_sends_one_request_per_active_device_with_fixed_words(client, her, fcm, caplog):
    user, headers = her
    register(client, headers)
    register(client, headers, token=TOKEN_B, platform="ios")
    PushDevice.objects.create(user=user, token="fcmTokenC:inactive", platform="android", is_active=False)
    with caplog.at_level(logging.DEBUG):
        message = reply_notice(user, text=f"Your care team sent you a message. {SECRET}")
    row = message.results[IN_APP][0]
    assert len(fcm.token_calls) == 1  # one access token, reused
    assert sorted(s["message"]["token"] for s in fcm.sends) == sorted([TOKEN_A, TOKEN_B])
    for sent in fcm.sends:
        assert sent["headers"]["Authorization"] == f"Bearer {ACCESS_TOKEN}"
        payload = sent["message"]
        assert payload["notification"] == {"title": "Your care team replied", "body": "Open MomCare to read it"}
        assert payload["data"] == {"type": "care_message_reply", "route": "/messages", "notification_id": str(row.pk)}
        assert payload["android"]["notification"]["channel_id"] == "care_messages"
        dumped = json.dumps(payload)
        assert SECRET not in dumped and "Amina" not in dumped and "sent you a message" not in dumped
    # Never the device token, the access token or the key in any log line.
    logged = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (TOKEN_A, TOKEN_B, ACCESS_TOKEN, "PRIVATE KEY", SECRET):
        assert secret not in logged
    assert "2 sent" in logged


def test_urdu_words_when_her_language_is_urdu(client, auth, fcm):
    user = make_app_user("push-urdu@app.test", language="ur")
    register(client, auth(user.email, PASSWORD))
    reply_notice(user)
    (sent,) = fcm.sends
    wording = push.PUSH_TYPES[Notification.TYPE_CARE_MESSAGE_REPLY]
    assert sent["message"]["notification"] == {"title": wording.title["ur"], "body": wording.body["ur"]}


def test_unregistered_deactivates_that_device_only(client, her, fcm):
    user, headers = her
    register(client, headers)
    register(client, headers, token=TOKEN_B, platform="ios")
    fcm.answers[TOKEN_B] = UNREGISTERED
    reply_notice(user)
    assert PushDevice.objects.get(token=TOKEN_A).is_active
    gone = PushDevice.objects.get(token=TOKEN_B)
    assert not gone.is_active and gone.deactivated_at is not None
    fcm.sends.clear()
    reply_notice(user)
    assert [s["message"]["token"] for s in fcm.sends] == [TOKEN_A]


def test_an_fcm_error_never_breaks_the_producer(client, her, fcm):
    user, headers = her
    register(client, headers)
    fcm.answers[TOKEN_A] = (500, {"error": {"code": 500}})
    message = reply_notice(user)
    assert Notification.objects.filter(recipient=user).count() == 1
    assert PushDevice.objects.get().is_active  # a 500 is not "unregistered"
    assert push.send_notification_push(message.results[IN_APP][0].pk)["failed"] == 1


def test_other_notification_types_never_push(client, her, fcm):
    user, headers = her
    register(client, headers)
    for kind in (Notification.TYPE_APPOINTMENT_REMINDER, Notification.TYPE_ALERT_RAISED, "anything_else"):
        message = notify([user], notification_type=kind, text=SECRET, channels=(IN_APP, PUSH))
        assert message.results[PUSH] == []
        # Even the worker form refuses a type off the list.
        assert push.send_notification_push(message.results[IN_APP][0].pk)["sent"] == 0
    assert fcm.sends == [] and fcm.token_calls == []
    assert set(push.PUSH_TYPES) == {Notification.TYPE_CARE_MESSAGE_REPLY}


def test_no_device_no_request(her, fcm):
    user, _ = her
    reply_notice(user)
    assert fcm.sends == [] and fcm.token_calls == []


def test_a_muted_type_does_not_push(client, her, fcm, monkeypatch):
    """Preferences: a type she muted in-app writes no row, so nothing pushes.
    (care_message_reply is not mutable today; the rule is checked by making it
    so for the test.)"""
    user, headers = her
    register(client, headers)
    monkeypatch.setattr(
        Notification,
        "MUTABLE_IN_APP_TYPES",
        (*Notification.MUTABLE_IN_APP_TYPES, Notification.TYPE_CARE_MESSAGE_REPLY),
    )
    NotificationPreference.objects.create(user=user, muted_in_app_types=[Notification.TYPE_CARE_MESSAGE_REPLY])
    reply_notice(user)
    assert fcm.sends == []


def test_the_project_id_setting_wins_over_the_json(client, her, fcm, settings):
    settings.FCM_PROJECT_ID = "another-project"
    user, headers = her
    register(client, headers)
    reply_notice(user)
    assert fcm.sends == [] and fcm.other_calls == [push.SEND_URL.format(project_id="another-project")]
