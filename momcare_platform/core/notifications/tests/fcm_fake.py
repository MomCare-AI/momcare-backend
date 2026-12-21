"""A stand-in for Google's token endpoint and FCM, at the HTTP layer.

``httpx.post`` is replaced for the test: nothing leaves the machine. The
service account is a real RSA key generated here, so the JWT signing path runs
for real."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from momcare_platform.core.notifications import push

ACCESS_TOKEN = "ya29.fake-access-token-never-logged"
PROJECT_ID = "momcare-test-project"


def service_account_json() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    return json.dumps(
        {
            "type": "service_account",
            "project_id": PROJECT_ID,
            "private_key_id": "fake-key-id",
            "private_key": pem,
            "client_email": "push@momcare-test-project.iam.gserviceaccount.com",
            "token_uri": "https://evil.example/token",  # ignored: the fixed Google URL is used
        }
    )


@dataclass
class FakeFcm:
    token_calls: list = field(default_factory=list)
    sends: list = field(default_factory=list)
    # device token -> (status, json body)
    answers: dict = field(default_factory=dict)
    other_calls: list = field(default_factory=list)

    def post(self, url, *args, **kwargs):
        request = httpx.Request("POST", url)
        if url == push.TOKEN_URL:
            self.token_calls.append(kwargs.get("data"))
            return httpx.Response(200, json={"access_token": ACCESS_TOKEN, "expires_in": 3600}, request=request)
        if url == push.SEND_URL.format(project_id=PROJECT_ID):
            message = kwargs["json"]["message"]
            self.sends.append({"message": message, "headers": kwargs.get("headers", {})})
            status, body = self.answers.get(message["token"], (200, {"name": "projects/x/messages/1"}))
            return httpx.Response(status, json=body, request=request)
        self.other_calls.append(url)
        return httpx.Response(599, request=request)


UNREGISTERED = (
    404,
    {
        "error": {
            "code": 404,
            "status": "NOT_FOUND",
            "details": [{"@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError", "errorCode": "UNREGISTERED"}],
        }
    },
)


@pytest.fixture
def fcm(monkeypatch, settings):
    """Push switched on with fake credentials; every HTTP call recorded."""
    push.reset_state()
    settings.FCM_SERVICE_ACCOUNT_JSON = service_account_json()
    settings.FCM_PROJECT_ID = ""
    fake = FakeFcm()
    monkeypatch.setattr(push.httpx, "post", fake.post)
    yield fake
    push.reset_state()


@pytest.fixture
def fcm_off(monkeypatch, settings):
    """No credentials; any HTTP call would be recorded (and must not happen)."""
    push.reset_state()
    settings.FCM_SERVICE_ACCOUNT_JSON = ""
    settings.FCM_PROJECT_ID = ""
    fake = FakeFcm()
    monkeypatch.setattr(push.httpx, "post", fake.post)
    yield fake
    push.reset_state()
