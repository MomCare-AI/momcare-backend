"""Review batch 41: signing in again with the right password does not wipe the
wrong-code count of an account that still owes its code."""

from __future__ import annotations

import pytest

from .test_phase9_mfa import VERIFY, _login, admin_user, enrolled  # noqa: F401

pytestmark = pytest.mark.django_db


def _wrong_code(client, token):
    return client.post(VERIFY, data={"mfa_token": token, "code": "000000"}, content_type="application/json")


def test_a_fresh_password_step_does_not_reset_wrong_codes(client, enrolled, settings):  # noqa: F811
    token = _login(client).json()["mfa_token"]
    for _ in range(settings.LOGIN_FAILURE_LIMIT - 1):
        assert _wrong_code(client, token).status_code == 400

    # The password again: before the fix this cleared the count to zero.
    fresh = _login(client)
    assert fresh.status_code == 200
    assert _wrong_code(client, fresh.json()["mfa_token"]).status_code == 400

    # That was the limit-th wrong code: the account is locked now.
    assert _login(client).status_code == 429


def test_an_account_without_an_authenticator_still_resets_on_success(client, admin_user, settings):  # noqa: F811
    for _ in range(settings.LOGIN_FAILURE_LIMIT - 1):
        assert _login(client, password="wrong-password-1").status_code == 401
    assert _login(client).status_code == 200
    for _ in range(settings.LOGIN_FAILURE_LIMIT - 1):
        assert _login(client, password="wrong-password-1").status_code == 401
    assert _login(client).status_code == 200
