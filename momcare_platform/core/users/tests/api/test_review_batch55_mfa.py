"""Review batch 55: a wrong two-factor code on the recovery-code and switch-off
endpoints counts toward the account's lockout; with two-factor sign-in
required, /admin/ refuses a platform account without an authenticator."""

import pytest
from django.conf import settings as dj

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.common.throttling import LoginFailureLimiter
from momcare_platform.core.users.models import AuthEvent, User
from momcare_platform.core.users.tests.api.test_phase9_mfa import _code, admin_user, enrolled  # noqa: F401

pytestmark = pytest.mark.django_db
EMAIL = "mfa-root@momcare.test"


def _wrong_codes(secret, settings):
    good = {_code(secret, offset) for offset in (-30, 0, 30)}
    wrong = [
        c for c in ("000000", "111111", "222222", "333333", "444444", "555555", "666666", "777777") if c not in good
    ]
    return wrong[: settings.LOGIN_FAILURE_LIMIT]


@pytest.mark.parametrize(
    ("url", "extra"),
    [("/api/auth/mfa/recovery-codes/", {}), ("/api/auth/mfa/disable/", {"password": DEFAULT_PASSWORD})],
)
def test_wrong_codes_count_toward_the_lockout(client, enrolled, settings, url, extra):  # noqa: F811
    secret, _codes, headers = enrolled
    for code in _wrong_codes(secret, settings):
        response = client.post(url, data={"code": code, **extra}, content_type="application/json", **headers)
        assert response.status_code == 400, response.content
    assert LoginFailureLimiter.is_locked(EMAIL)
    assert AuthEvent.objects.filter(kind=AuthEvent.KIND_MFA_FAILED, reason="mfa_manage").exists()
    # Locked: even the right code waits.
    right = client.post(url, data={"code": _code(secret), **extra}, content_type="application/json", **headers)
    assert right.status_code == 429


def test_admin_login_needs_an_authenticator_when_required(client, admin_user, settings):  # noqa: F811
    settings.MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED = True
    User.objects.filter(pk=admin_user.pk).update(is_staff=True, is_superuser=True)
    response = client.post(
        f"/{dj.ADMIN_URL}login/", {"username": EMAIL, "password": DEFAULT_PASSWORD, "otp": "", "next": "/"}
    )
    assert response.status_code == 200 and "_auth_user_id" not in client.session


def test_admin_login_unchanged_when_not_required(client, admin_user, settings):  # noqa: F811
    settings.MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED = False
    User.objects.filter(pk=admin_user.pk).update(is_staff=True, is_superuser=True)
    response = client.post(
        f"/{dj.ADMIN_URL}login/", {"username": EMAIL, "password": DEFAULT_PASSWORD, "otp": "", "next": "/"}
    )
    assert response.status_code == 302 and "_auth_user_id" in client.session
