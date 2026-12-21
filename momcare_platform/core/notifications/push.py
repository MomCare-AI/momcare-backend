"""Push notifications through Firebase Cloud Messaging, HTTP v1 (22 Dec 2026).

Design: docs/design/2026-12-22-push-notifications-design.md.

**Which notifications push** is the allow-list ``PUSH_TYPES``: a notification
type pushes only if it is a key there, with its own fixed wording. Today that
is ``care_message_reply`` alone. To push another type (an appointment
reminder, say): add an entry here (title and body in English and Urdu, the
app route, the Android channel), then let its producer ask ``notify()`` for
the ``push`` channel beside ``in_app``. Nothing else changes.

**What a push carries** is the entry's fixed words, the notification type, the
app route and the notification's id -- never the notification's own text, a
name, a message or anything clinical. The phone shows it on the lock screen,
where anybody holding the phone can read it.

**Credentials**: ``DJANGO_FCM_SERVICE_ACCOUNT_JSON`` (the whole service-account
JSON) and ``DJANGO_FCM_PROJECT_ID`` (else the JSON's ``project_id``). Without
them the channel is switched off: it logs that once, sends nothing and never
raises. The JSON, the OAuth access token and a device token are never logged
or returned; the log has counts and HTTP status codes only.

An access token is minted from the service account (a JWT signed with its
private key via ``google-auth``, exchanged at Google's token endpoint over
``httpx``) and kept in memory until shortly before it expires. FCM answering
404 / ``UNREGISTERED`` for a token deactivates that device.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass

import httpx
from django.conf import settings
from django.utils import timezone

from momcare_platform.core.notifications.models import Notification, PushDevice

logger = logging.getLogger(__name__)

TOKEN_URL = "https://oauth2.googleapis.com/token"
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
SEND_URL = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
HTTP_TIMEOUT = 10.0


@dataclass(frozen=True)
class PushWording:
    """What one notification type shows on the phone. Fixed words only."""

    title: dict[str, str]
    body: dict[str, str]
    route: str
    android_channel: str

    def for_language(self, language: str) -> tuple[str, str]:
        lang = language if language in self.title else "en"
        return self.title[lang], self.body[lang]


#: The allow-list. A type not here never pushes, whoever asks.
PUSH_TYPES: dict[str, PushWording] = {
    Notification.TYPE_CARE_MESSAGE_REPLY: PushWording(
        title={"en": "Your care team replied", "ur": "آپ کی نگہداشت کی ٹیم نے جواب دیا"},
        body={"en": "Open MomCare to read it", "ur": "پڑھنے کے لیے MomCare کھولیں"},
        route="/messages",
        android_channel="care_messages",
    ),
}


def pushes(notification_type: str) -> bool:
    return notification_type in PUSH_TYPES


# ── Credentials ──────────────────────────────────────────────────────────────

_lock = threading.Lock()
_disabled_logged = False
_access_tokens: dict[str, tuple[str, float]] = {}


@dataclass(frozen=True)
class _Credentials:
    project_id: str
    info: dict
    cache_key: str


def _credentials() -> _Credentials | None:
    """The configured service account, or None (channel off). Never raises."""
    raw = (getattr(settings, "FCM_SERVICE_ACCOUNT_JSON", "") or "").strip()
    if not raw:
        return None
    try:
        info = json.loads(raw)
    except ValueError:
        logger.warning("Push: DJANGO_FCM_SERVICE_ACCOUNT_JSON is not valid JSON; push is off.")
        return None
    if not isinstance(info, dict) or not info.get("private_key") or not info.get("client_email"):
        logger.warning("Push: the service-account JSON lacks private_key or client_email; push is off.")
        return None
    project_id = (getattr(settings, "FCM_PROJECT_ID", "") or "").strip() or str(info.get("project_id") or "")
    if not project_id:
        logger.warning("Push: no Firebase project id (DJANGO_FCM_PROJECT_ID or the JSON's project_id); push is off.")
        return None
    # A digest of the credentials keys the access-token cache, so a rotated key
    # never reuses the old token. The digest itself is never logged.
    cache_key = hashlib.sha256(raw.encode()).hexdigest()
    return _Credentials(project_id=project_id, info=info, cache_key=cache_key)


def enabled() -> bool:
    """True when credentials are configured. Logs "off" once per process."""
    global _disabled_logged  # noqa: PLW0603
    if _credentials() is not None:
        return True
    if not _disabled_logged:
        _disabled_logged = True
        logger.info("Push notifications are off: no Firebase credentials configured.")
    return False


def _mint_access_token(creds: _Credentials) -> str | None:
    from google.auth import crypt, jwt  # noqa: PLC0415 - only when push is on

    now = int(time.time())
    try:
        signer = crypt.RSASigner.from_service_account_info(creds.info)
        assertion = jwt.encode(
            signer,
            {
                "iss": creds.info["client_email"],
                "scope": FCM_SCOPE,
                "aud": TOKEN_URL,
                "iat": now,
                "exp": now + 3600,
            },
        )
    except Exception:  # noqa: BLE001 - a bad key must never break a request
        logger.warning("Push: could not sign with the service-account key; nothing sent.")
        return None
    try:
        response = httpx.post(
            TOKEN_URL,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion.decode() if isinstance(assertion, bytes) else assertion,
            },
            timeout=HTTP_TIMEOUT,
        )
    except httpx.HTTPError:
        logger.warning("Push: Google's token endpoint could not be reached; nothing sent.")
        return None
    if response.status_code != 200:
        logger.warning("Push: Google's token endpoint answered %s; nothing sent.", response.status_code)
        return None
    try:
        body = response.json()
        token = str(body["access_token"])
        lifetime = int(body.get("expires_in", 3600))
    except ValueError, KeyError, TypeError:
        logger.warning("Push: Google's token endpoint answered without a token; nothing sent.")
        return None
    with _lock:
        # Renew five minutes early.
        _access_tokens[creds.cache_key] = (token, time.time() + max(lifetime - 300, 60))
    return token


def _access_token(creds: _Credentials) -> str | None:
    with _lock:
        cached = _access_tokens.get(creds.cache_key)
    if cached and cached[1] > time.time():
        return cached[0]
    return _mint_access_token(creds)


def _forget_access_token(creds: _Credentials) -> None:
    with _lock:
        _access_tokens.pop(creds.cache_key, None)


def reset_state() -> None:
    """Tests: forget cached access tokens and the logged-once flag."""
    global _disabled_logged  # noqa: PLW0603
    with _lock:
        _access_tokens.clear()
    _disabled_logged = False


# ── Sending ──────────────────────────────────────────────────────────────────


def build_message(device_token: str, *, notification_type: str, notification_id, language: str) -> dict:
    """The FCM v1 ``message`` for one device: the allow-list's fixed words and
    three data keys, nothing else."""
    wording = PUSH_TYPES[notification_type]
    title, body = wording.for_language(language)
    return {
        "token": device_token,
        "notification": {"title": title, "body": body},
        "data": {
            "type": notification_type,
            "route": wording.route,
            "notification_id": str(notification_id),
        },
        "android": {"priority": "high", "notification": {"channel_id": wording.android_channel}},
        "apns": {"payload": {"aps": {"sound": "default"}}},
    }


def _unregistered(response: httpx.Response) -> bool:
    if response.status_code == 404:
        return True
    try:
        details = response.json().get("error", {}).get("details", [])
    except ValueError, AttributeError:
        return False
    return any(isinstance(d, dict) and d.get("errorCode") == "UNREGISTERED" for d in details)


def send_notification_push(notification_id) -> dict:
    """Push one notification to its recipient's active devices.

    The worker form and the inline form are the same: it loads the row by id
    (under the bypass: a worker has no tenant, and her row before enrolment has
    no hospital) and reads only that row's own recipient's devices. Never
    raises. Returns counts (for tests and the log)."""
    counts = {"sent": 0, "failed": 0, "unregistered": 0}
    try:
        return _send(notification_id, counts)
    except Exception:  # noqa: BLE001 - a push must never break its producer
        logger.exception("Push: unexpected failure; nothing more sent for this notification.")
        return counts


def _send(notification_id, counts: dict) -> dict:
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

    creds = _credentials()
    if creds is None:
        enabled()  # logs "off" once
        return counts
    with bypass_rls():
        notification = (
            Notification.objects.select_related("recipient")
            .filter(pk=notification_id)
            .only("id", "notification_type", "recipient__id", "recipient__language", "recipient__is_active")
            .first()
        )
        if notification is None or not pushes(notification.notification_type):
            return counts
        if not notification.recipient.is_active:
            return counts
        devices = list(PushDevice.objects.filter(user_id=notification.recipient_id, is_active=True))
    if not devices:
        return counts
    access_token = _access_token(creds)
    if access_token is None:
        counts["failed"] = len(devices)
        return counts
    url = SEND_URL.format(project_id=creds.project_id)
    statuses: list[int] = []
    gone: list = []
    for device in devices:
        message = build_message(
            device.token,
            notification_type=notification.notification_type,
            notification_id=notification.pk,
            language=notification.recipient.language or "en",
        )
        try:
            response = httpx.post(
                url,
                json={"message": message},
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=HTTP_TIMEOUT,
            )
        except httpx.HTTPError:
            counts["failed"] += 1
            statuses.append(0)
            continue
        statuses.append(response.status_code)
        if response.status_code == 200:
            counts["sent"] += 1
        elif _unregistered(response):
            counts["unregistered"] += 1
            gone.append(device.pk)
        else:
            counts["failed"] += 1
            if response.status_code == 401:
                _forget_access_token(creds)
    if gone:
        PushDevice.objects.filter(pk__in=gone).update(
            is_active=False, deactivated_at=timezone.now(), updated_at=timezone.now()
        )
    logger.info(
        "Push %s: %d sent, %d failed, %d unregistered (HTTP %s).",
        notification.notification_type,
        counts["sent"],
        counts["failed"],
        counts["unregistered"],
        ",".join(str(code) for code in statuses),
    )
    return counts


# ── Devices ──────────────────────────────────────────────────────────────────


def deactivate_for_session(session_id) -> int:
    """A sign-in ended: the devices it registered stop receiving pushes."""
    if not session_id:
        return 0
    now = timezone.now()
    return PushDevice.objects.filter(session_id=session_id, is_active=True).update(
        is_active=False, deactivated_at=now, updated_at=now
    )


def deactivate_for_user(user) -> int:
    """Every sign-in of the account ended: none of its devices pushes."""
    now = timezone.now()
    return PushDevice.objects.filter(user=user, is_active=True).update(
        is_active=False, deactivated_at=now, updated_at=now
    )


def deactivate_token(user, token: str) -> int:
    """The app signed out (or asked to stop): that device of this account only."""
    now = timezone.now()
    return PushDevice.objects.filter(user=user, token=token, is_active=True).update(
        is_active=False, deactivated_at=now, updated_at=now
    )
