"""Review batch 49: sign-in hardening.

* Turning two-factor sign-in on needs the password (a stolen session could
  switch it on with its own authenticator and lock the owner out).
* A wrong password when changing it (or switching two-factor off) counts
  toward the account's sign-in lockout and is a security event.
"""

from __future__ import annotations

import time

import pytest
from django.conf import settings

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.users import mfa
from momcare_platform.core.users.models import AuthEvent

pytestmark = pytest.mark.django_db

CHANGE = "/api/auth/password/change/"
NEW = "A-brand-new-passphrase-2026"


def post(client, url, headers, body):
    return client.post(url, data=body, content_type="application/json", **headers)


def test_two_factor_is_not_turned_on_without_the_password(client, make_hospital, auth):
    hospital = make_hospital("Mfa Password Maternity")
    headers = auth(hospital.admin.email)
    secret = client.post("/api/auth/mfa/setup/", **headers).json()["secret"]
    code = mfa.code_at(secret, time.time() - 30)
    for body in ({"code": code}, {"code": code, "password": "not-hers"}):
        refused = post(client, "/api/auth/mfa/confirm/", headers, body)
        assert refused.status_code == 400 and refused.json()["code"] == "invalid_password", body
    assert not mfa.is_enrolled(hospital.admin)
    on = post(client, "/api/auth/mfa/confirm/", headers, {"code": code, "password": hospital.password})
    assert on.status_code == 200, on.content


def test_wrong_current_passwords_lock_the_account_like_sign_in(client, make_hospital, auth):
    hospital = make_hospital("Guessing Maternity")
    headers = auth(hospital.admin.email)
    for _ in range(settings.LOGIN_FAILURE_LIMIT):
        wrong = post(client, CHANGE, headers, {"current_password": "guess", "new_password": NEW})
        assert wrong.status_code == 400
    # Locked now: even the right password is refused until the window passes.
    locked = post(client, CHANGE, headers, {"current_password": hospital.password, "new_password": NEW})
    assert locked.status_code == 429
    hospital.admin.refresh_from_db()
    assert hospital.admin.check_password(hospital.password)
    with bypass_rls():
        assert (
            AuthEvent.objects.filter(
                user=hospital.admin, kind=AuthEvent.KIND_LOGIN_FAILED, reason="password_check"
            ).count()
            == settings.LOGIN_FAILURE_LIMIT
        )
