"""Review batch 41: the Django admin sign-in asks an enrolled account for its
code and limits failed attempts like the API sign-in."""

from __future__ import annotations

import pytest
from django.conf import settings as django_settings

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.users.models import AuthEvent, User
from momcare_platform.core.users.tests.api.test_phase9_mfa import _code, admin_user, enrolled  # noqa: F401

pytestmark = pytest.mark.django_db

LOGIN = f"/{django_settings.ADMIN_URL}login/"
EMAIL = "mfa-root@momcare.test"


def _admin_login(client, password=DEFAULT_PASSWORD, otp=""):
    return client.post(LOGIN, {"username": EMAIL, "password": password, "otp": otp, "next": "/"})


def _signed_in(client) -> bool:
    return "_auth_user_id" in client.session


@pytest.fixture
def staff_flag(admin_user):  # noqa: F811
    User.objects.filter(pk=admin_user.pk).update(is_staff=True, is_superuser=True)


def test_an_enrolled_account_needs_its_code_too(client, staff_flag, enrolled):  # noqa: F811
    secret, _codes, _ = enrolled
    client.logout()
    refused = _admin_login(client)
    assert refused.status_code == 200 and not _signed_in(client)
    assert AuthEvent.objects.filter(kind=AuthEvent.KIND_MFA_FAILED).exists()

    ok = _admin_login(client, otp=_code(secret))
    assert ok.status_code == 302 and _signed_in(client)


def test_an_account_without_an_authenticator_signs_in_as_before(client, staff_flag):
    assert _admin_login(client).status_code == 302 and _signed_in(client)


def test_wrong_passwords_lock_the_admin_sign_in(client, staff_flag, settings):
    for _ in range(settings.LOGIN_FAILURE_LIMIT):
        assert _admin_login(client, password="not-the-password-1").status_code == 200
    locked = _admin_login(client)
    assert locked.status_code == 200 and not _signed_in(client)
    assert b"Too many failed sign-in attempts" in locked.content
    assert (
        AuthEvent.objects.filter(kind=AuthEvent.KIND_LOGIN_FAILED, reason="admin_login").count()
        == settings.LOGIN_FAILURE_LIMIT
    )
