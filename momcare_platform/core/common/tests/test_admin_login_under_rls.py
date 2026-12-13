"""The Django admin as production runs it: as a NOBYPASSRLS role.

A platform administrator belongs to no hospital and no NGO, so the users
table's policy hides the account from any lookup outside the bypass. Until
13 Dec 2026 the admin login form looked the account up that way and refused
every correct password, and a signed-in session's user came back anonymous.
Fault-injected: taking the bypass off the account lookup or off the login
form in ``AdminRLSBypassMiddleware`` makes these fail.
"""

from __future__ import annotations

import pytest
from django.conf import settings
from django.urls import reverse

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.users.models import Role, User
from momcare_platform.core.users.tests.test_login_under_rls import _become_app_role

pytestmark = pytest.mark.django_db


@pytest.fixture
def superuser():
    return User.objects.create_superuser(
        email="owner@admin-rls.test",
        password=DEFAULT_PASSWORD,
        first_name="Platform",
        last_name="Owner",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
    )


def _sign_in(client, email):
    return client.post(reverse("admin:login"), data={"username": email, "password": DEFAULT_PASSWORD})


def test_the_platform_owner_signs_in_to_the_admin_under_the_restricted_role(client, superuser):
    _become_app_role()

    response = _sign_in(client, superuser.email)

    assert response.status_code == 302, response.content[:300]  # signed in, sent on
    assert client.session["_auth_user_id"] == str(superuser.pk)


def test_a_signed_in_owner_stays_signed_in_under_the_restricted_role(client, superuser):
    _become_app_role()
    assert _sign_in(client, superuser.email).status_code == 302

    index = client.get(reverse("admin:index"))
    users = client.get(reverse("admin:users_user_changelist"))

    assert index.status_code == 200
    assert users.status_code == 200
    assert superuser.email.encode() in users.content


def test_hospital_staff_still_cannot_sign_in_to_the_admin(client, make_hospital):
    hospital = make_hospital("Admin RLS Hospital")
    _become_app_role()

    response = _sign_in(client, hospital.admin.email)

    assert response.status_code == 200  # the form again, with its error
    assert "_auth_user_id" not in client.session


def test_an_anonymous_caller_is_sent_to_the_login_form(client, superuser):
    _become_app_role()

    response = client.get(reverse("admin:users_user_changelist"))

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("admin:login"))
