"""Phase 9: TOTP two-factor sign-in for platform admins (RFC 6238)."""

from __future__ import annotations

import base64
import time
from unittest.mock import patch

import pytest
from django.conf import settings

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users import mfa
from momcare_platform.core.users.models import AuthSession, MFARecoveryCode, Role, TOTPDevice, User

pytestmark = pytest.mark.django_db

LOGIN = "/api/auth/login/"
VERIFY = "/api/auth/mfa/verify/"
CONSOLE_URL = "/api/platform-admin/hospitals/"


# ── RFC 6238 appendix B (SHA-1, 8 digits, the ASCII seed "1234567890" x2) ────

RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()
RFC_VECTORS = [
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
]


@pytest.mark.parametrize(("at", "expected"), RFC_VECTORS)
def test_rfc_6238_test_vectors(at, expected):
    assert mfa.code_at(RFC_SECRET, at, digits=8) == expected


def test_six_digit_codes_are_the_last_six_of_the_rfc_values():
    # HOTP truncation: the 6-digit code is the 8-digit value mod 10^6.
    for at, expected in RFC_VECTORS:
        assert mfa.code_at(RFC_SECRET, at) == expected[-6:]


def test_one_step_of_drift_is_accepted_and_no_more():
    now = 1_700_000_000
    assert mfa.matching_step(RFC_SECRET, mfa.code_at(RFC_SECRET, now - 30), now=now) is not None
    assert mfa.matching_step(RFC_SECRET, mfa.code_at(RFC_SECRET, now + 30), now=now) is not None
    assert mfa.matching_step(RFC_SECRET, mfa.code_at(RFC_SECRET, now - 90), now=now) is None
    assert mfa.matching_step(RFC_SECRET, "12345", now=now) is None
    assert mfa.matching_step(RFC_SECRET, "abcdef", now=now) is None


# ── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture
def admin_user(db):
    return User.objects.create_user(
        email="mfa-root@momcare.test",
        password=DEFAULT_PASSWORD,
        first_name="Mfa",
        last_name="Root",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
    )


def _login(client, email=None, password=DEFAULT_PASSWORD, **extra):
    return client.post(
        LOGIN,
        data={"email": email or "mfa-root@momcare.test", "password": password},
        content_type="application/json",
        **extra,
    )


def _bearer(response) -> dict:
    return {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}


def _code(secret, offset=0):
    return mfa.code_at(secret, time.time() + offset)


@pytest.fixture
def enrolled(client, admin_user):
    """Enrol through the API; returns (secret, recovery codes, headers of the enrolling session)."""
    headers = _bearer(_login(client))
    setup = client.post("/api/auth/mfa/setup/", **headers)
    assert setup.status_code == 201, setup.content
    secret = setup.json()["secret"]
    # Use the previous step's code, so the next test code (current step) is still fresh.
    confirm = client.post(
        "/api/auth/mfa/confirm/",
        data={"password": DEFAULT_PASSWORD, "code": _code(secret, -30)},
        content_type="application/json",
        **headers,
    )
    assert confirm.status_code == 200, confirm.content
    return secret, confirm.json()["recovery_codes"], headers


# ── Enrolment ────────────────────────────────────────────────────────────────


def test_setup_returns_a_secret_and_provisioning_uri(client, admin_user):
    headers = _bearer(_login(client))
    body = client.post("/api/auth/mfa/setup/", **headers).json()
    assert len(body["secret"]) == 32
    assert body["provisioning_uri"].startswith("otpauth://totp/")
    assert "issuer=MomCare" in body["provisioning_uri"]
    assert body["digits"] == 6
    assert body["period"] == 30
    # Not on until confirmed: sign-in still works with the password alone.
    assert "access" in _login(client).json()


def test_confirm_needs_a_valid_code(client, admin_user):
    headers = _bearer(_login(client))
    client.post("/api/auth/mfa/setup/", **headers)
    response = client.post(
        "/api/auth/mfa/confirm/",
        data={"password": DEFAULT_PASSWORD, "code": "000000"},
        content_type="application/json",
        **headers,
    )
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_code"
    assert not mfa.is_enrolled(admin_user)


def test_confirm_turns_it_on_and_returns_hashed_recovery_codes(client, admin_user, enrolled):
    secret, codes, headers = enrolled
    assert len(codes) == 10
    assert mfa.is_enrolled(admin_user)
    with bypass_rls():
        stored = set(MFARecoveryCode.objects.filter(user=admin_user).values_list("code_hash", flat=True))
    assert len(stored) == 10
    assert not set(codes) & stored  # never the plaintext
    status = client.get("/api/auth/mfa/", **headers).json()
    assert status["enabled"] is True
    assert status["recovery_codes_remaining"] == 10
    assert status["this_session_verified"] is True
    assert client.post("/api/auth/mfa/setup/", **headers).status_code == 409
    assert PlatformAuditLog.objects.filter(action="mfa.enabled", actor=admin_user).count() == 1


def test_only_administrators_can_enrol(client, make_hospital, make_staff, auth):
    # Phase 23 (design A6) opened enrolment to hospital and NGO administrators
    # (opt-in); clinicians are still not offered it.
    hospital = make_hospital("No MFA For Nurses")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@nomfafornurses.test")
    headers = auth(nurse.email)
    assert client.post("/api/auth/mfa/setup/", **headers).status_code == 403
    assert client.get("/api/auth/mfa/", **headers).status_code == 403


# ── Sign-in step-up ──────────────────────────────────────────────────────────


def test_enrolled_login_returns_mfa_required_not_tokens(client, enrolled):
    response = _login(client)
    assert response.status_code == 200
    body = response.json()
    assert body["mfa_required"] is True
    assert body["mfa_token"]
    assert "access" not in body
    assert "refresh" not in body
    assert not response.cookies.get(settings.REFRESH_COOKIE_NAME)


def test_verify_with_a_code_signs_in_with_an_mfa_session(client, admin_user, enrolled):
    secret, _codes, _ = enrolled
    token = _login(client).json()["mfa_token"]

    response = client.post(VERIFY, data={"mfa_token": token, "code": _code(secret)}, content_type="application/json")

    assert response.status_code == 200, response.content
    assert response.json()["access"]
    assert response.json()["mfa_method"] == "totp"
    assert AuthSession.objects.filter(user=admin_user, mfa_verified=True).count() == 2
    assert client.get(CONSOLE_URL, **_bearer(response)).status_code == 200


def test_the_same_code_and_the_same_token_work_once(client, enrolled):
    secret, _codes, _ = enrolled
    code = _code(secret)
    token = _login(client).json()["mfa_token"]
    assert (
        client.post(VERIFY, data={"mfa_token": token, "code": code}, content_type="application/json").status_code
        == 200
    )

    # The token is spent.
    again = client.post(VERIFY, data={"mfa_token": token, "code": code}, content_type="application/json")
    assert again.status_code == 401
    # A fresh token with the same code: the code's time step is spent too.
    token2 = _login(client).json()["mfa_token"]
    replay = client.post(VERIFY, data={"mfa_token": token2, "code": code}, content_type="application/json")
    assert replay.status_code == 400
    assert replay.json()["code"] == "invalid_code"


def test_a_recovery_code_works_once(client, admin_user, enrolled):
    _secret, codes, _ = enrolled
    token = _login(client).json()["mfa_token"]
    response = client.post(
        VERIFY, data={"mfa_token": token, "recovery_code": codes[0].upper()}, content_type="application/json"
    )
    assert response.status_code == 200
    assert response.json()["mfa_method"] == "recovery_code"
    assert response.json()["recovery_codes_remaining"] == 9

    token = _login(client).json()["mfa_token"]
    reused = client.post(VERIFY, data={"mfa_token": token, "recovery_code": codes[0]}, content_type="application/json")
    assert reused.status_code == 400
    assert PlatformAuditLog.objects.filter(action="mfa.recovery_code_used").count() == 1


def test_wrong_codes_count_as_failed_sign_ins_and_lock(client, enrolled, settings):
    secret, _codes, _ = enrolled
    token = _login(client).json()["mfa_token"]
    for _ in range(settings.LOGIN_FAILURE_LIMIT):
        assert (
            client.post(
                VERIFY, data={"mfa_token": token, "code": "000000"}, content_type="application/json"
            ).status_code
            == 400
        )
    locked = client.post(VERIFY, data={"mfa_token": token, "code": _code(secret)}, content_type="application/json")
    assert locked.status_code == 429


def test_a_forged_or_expired_token_is_refused(client, enrolled, settings):
    secret, _codes, _ = enrolled
    assert (
        client.post(
            VERIFY, data={"mfa_token": "forged", "code": _code(secret)}, content_type="application/json"
        ).status_code
        == 401
    )
    token = _login(client).json()["mfa_token"]
    with patch(
        "django.core.signing.time.time", return_value=time.time() + settings.MOMCARE_MFA_LOGIN_TOKEN_SECONDS + 5
    ):
        expired = client.post(
            VERIFY, data={"mfa_token": token, "code": _code(secret)}, content_type="application/json"
        )
    assert expired.status_code == 401


def test_a_web_password_step_cannot_finish_as_mobile(client, enrolled):
    secret, _codes, _ = enrolled
    token = _login(client).json()["mfa_token"]
    response = client.post(
        VERIFY,
        data={"mfa_token": token, "code": _code(secret)},
        content_type="application/json",
        HTTP_X_CLIENT_TYPE="mobile",
    )
    assert response.status_code == 400
    assert response.json()["code"] == "client_mismatch"


def test_confirming_ends_the_accounts_other_sessions(client, admin_user):
    other_headers = _bearer(_login(client))
    headers = _bearer(_login(client))
    secret = client.post("/api/auth/mfa/setup/", **headers).json()["secret"]
    client.post(
        "/api/auth/mfa/confirm/",
        data={"password": DEFAULT_PASSWORD, "code": _code(secret)},
        content_type="application/json",
        **headers,
    )
    assert client.get("/api/auth/me/", **other_headers).status_code == 401
    assert client.get("/api/auth/me/", **headers).status_code == 200


# ── The platform-wide requirement ────────────────────────────────────────────


def test_required_setting_blocks_an_unenrolled_admin_until_enrolment(client, admin_user, settings):
    settings.MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED = True
    headers = _bearer(_login(client))

    refused = client.get(CONSOLE_URL, **headers)
    assert refused.status_code == 403
    assert refused.json()["code"] == "mfa_required"
    # The AI settings and band-model endpoints are platform-admin endpoints too.
    assert client.get("/api/platform-admin/ai-config/", **headers).status_code == 403
    assert client.get("/api/platform-admin/device-models/", **headers).status_code == 403

    # Enrolment stays open to the same session, and confirming marks it.
    secret = client.post("/api/auth/mfa/setup/", **headers).json()["secret"]
    client.post(
        "/api/auth/mfa/confirm/",
        data={"password": DEFAULT_PASSWORD, "code": _code(secret)},
        content_type="application/json",
        **headers,
    )
    assert client.get(CONSOLE_URL, **headers).status_code == 200
    # And it cannot be switched off while required.
    disable = client.post(
        "/api/auth/mfa/disable/",
        data={"password": DEFAULT_PASSWORD, "code": _code(secret, 30)},
        content_type="application/json",
        **headers,
    )
    assert disable.status_code == 403


def test_off_by_default_so_the_live_admin_keeps_working(client, admin_user):
    """The production constraint: a deploy must not lock out a platform admin
    who has no authenticator."""
    assert settings.MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED is False
    assert client.get(CONSOLE_URL, **_bearer(_login(client))).status_code == 200


def test_disable_needs_password_and_code(client, admin_user, enrolled):
    secret, _codes, headers = enrolled
    bad_password = client.post(
        "/api/auth/mfa/disable/",
        data={"password": "wrong", "code": _code(secret)},
        content_type="application/json",
        **headers,
    )
    assert bad_password.status_code == 400
    bad_code = client.post(
        "/api/auth/mfa/disable/",
        data={"password": DEFAULT_PASSWORD, "code": "000000"},
        content_type="application/json",
        **headers,
    )
    assert bad_code.status_code == 400
    ok = client.post(
        "/api/auth/mfa/disable/",
        data={"password": DEFAULT_PASSWORD, "code": _code(secret)},
        content_type="application/json",
        **headers,
    )
    assert ok.status_code == 200
    assert not mfa.is_enrolled(admin_user)
    assert "access" in _login(client).json()


def test_recovery_codes_can_be_replaced(client, admin_user, enrolled):
    secret, old_codes, headers = enrolled
    response = client.post(
        "/api/auth/mfa/recovery-codes/", data={"code": _code(secret)}, content_type="application/json", **headers
    )
    assert response.status_code == 200
    new_codes = response.json()["recovery_codes"]
    assert len(new_codes) == 10
    assert not set(new_codes) & set(old_codes)
    token = _login(client).json()["mfa_token"]
    stale = client.post(
        VERIFY, data={"mfa_token": token, "recovery_code": old_codes[0]}, content_type="application/json"
    )
    assert stale.status_code == 400


def test_hospital_sessions_cannot_read_the_two_factor_tables(admin_user, enrolled, make_hospital):
    """Platform-only RLS: under a hospital's tenant context (and without the
    bypass) the tables read empty. The local role bypasses RLS, so this asserts
    the policy text instead (``scripts/verify_rls.py`` proves it on a real role)."""
    from django.db import connection  # noqa: PLC0415

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename, qual FROM pg_policies WHERE tablename IN ('users_totpdevice', 'users_mfarecoverycode')"
        )
        rows = dict(cursor.fetchall())
    assert set(rows) == {"users_totpdevice", "users_mfarecoverycode"}
    for qual in rows.values():
        assert "rls_bypass" in qual
        assert "current_org_id" not in qual
    with bypass_rls():
        assert TOTPDevice.objects.filter(user=admin_user).exists()


# ── Review fixes (12 Dec 2026) ───────────────────────────────────────────────


def test_a_code_of_non_ascii_digits_is_refused_not_a_500(client, enrolled):
    token = _login(client).json()["mfa_token"]
    response = client.post(VERIFY, data={"mfa_token": token, "code": "²²²²²²"}, content_type="application/json")
    assert response.status_code == 400, response.content
    assert mfa.matching_step(RFC_SECRET, "١٢٣٤٥٦") is None


def test_disable_with_a_non_text_password_is_a_400(client, enrolled, admin_user, settings):
    """Production's first hasher is Argon2, which calls .encode() on the
    password: a number there was a 500 (the test hasher hid it)."""
    from django.contrib.auth.hashers import make_password  # noqa: PLC0415

    settings.PASSWORD_HASHERS = [
        "django.contrib.auth.hashers.Argon2PasswordHasher",
        "django.contrib.auth.hashers.MD5PasswordHasher",
    ]
    User.objects.filter(pk=admin_user.pk).update(password=make_password(DEFAULT_PASSWORD, hasher="argon2"))
    secret, _codes, headers = enrolled
    response = client.post(
        "/api/auth/mfa/disable/",
        data={"password": 12345, "code": _code(secret)},
        content_type="application/json",
        **headers,
    )
    assert response.status_code == 400, response.content
    assert response.json()["code"] == "invalid_password"


def test_a_login_token_is_spent_once(admin_user):
    """cache.add: of two parallel verifies only one may finish the sign-in."""
    payload = mfa.read_login_token(mfa.issue_login_token(admin_user, "web"))
    assert payload is not None
    assert mfa.spend_login_token(payload) is True
    assert mfa.spend_login_token(payload) is False
