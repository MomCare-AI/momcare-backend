"""``User.last_login`` -- what the platform console and the NGO team list show
as "last sign-in".

``SIMPLE_JWT["UPDATE_LAST_LOGIN"]`` is True, but it only acts inside
SimpleJWT's own token view; sign-in here mints tokens through
``sessions.start_session``, so nothing ever wrote the column and every account
read "never" (seen on the live console, 9 Dec 2026).
"""

import json

import pytest
from django.conf import settings
from django.utils import timezone
from rest_framework.test import APIClient

from momcare_platform.core.users.models import User

pytestmark = pytest.mark.django_db

LOGIN = "/api/auth/login/"
REFRESH = "/api/auth/refresh/"
MOBILE = {"HTTP_X_CLIENT_TYPE": "mobile"}


def post(client, url, body, headers=None):
    return client.post(url, data=json.dumps(body), content_type="application/json", **(headers or {}))


def _fresh(user):
    return User.objects.get(pk=user.pk)


def test_a_sign_in_stamps_the_last_sign_in(make_hospital):
    """Fault-injected: removing the ``_record_last_login`` call from
    ``_signed_in_response`` leaves it empty and this fails."""
    hospital = make_hospital("Last Login Hospital")
    assert _fresh(hospital.admin).last_login is None
    before = timezone.now()

    response = post(APIClient(), LOGIN, {"email": hospital.admin.email, "password": hospital.password})

    assert response.status_code == 200
    stamped = _fresh(hospital.admin).last_login
    assert stamped is not None and before <= stamped <= timezone.now()


def test_a_mobile_sign_in_stamps_it_too(make_hospital):
    hospital = make_hospital("Mobile Last Login Hospital")

    response = post(APIClient(), LOGIN, {"email": hospital.admin.email, "password": hospital.password}, MOBILE)

    assert response.status_code == 200
    assert _fresh(hospital.admin).last_login is not None


def test_a_failed_sign_in_does_not_stamp_it(make_hospital):
    hospital = make_hospital("Failed Last Login Hospital")

    response = post(APIClient(), LOGIN, {"email": hospital.admin.email, "password": "not-the-password"})

    assert response.status_code == 401
    assert _fresh(hospital.admin).last_login is None


def test_a_refresh_is_not_a_sign_in(make_hospital):
    """The web app refreshes on every page load; that must not read as a new
    sign-in."""
    hospital = make_hospital("Refresh Last Login Hospital")
    api = APIClient()
    post(api, LOGIN, {"email": hospital.admin.email, "password": hospital.password})
    first = _fresh(hospital.admin).last_login

    assert post(api, REFRESH, {}).status_code == 200

    assert _fresh(hospital.admin).last_login == first


def test_a_sign_in_does_not_count_as_an_edit_of_the_account(make_hospital):
    """A queryset update, not ``save()``: ``updated_at`` (which the console
    sorts and audits by) must not move on every sign-in."""
    hospital = make_hospital("Edit Stamp Hospital")
    before = _fresh(hospital.admin).updated_at

    post(APIClient(), LOGIN, {"email": hospital.admin.email, "password": hospital.password})

    assert _fresh(hospital.admin).updated_at == before


def test_every_role_that_can_sign_in_gets_it(make_hospital, make_staff):
    hospital = make_hospital("Staff Last Login Hospital")
    make_staff(hospital.org, settings.ROLE_NURSE, "nurse@stafflastlogin.test")

    response = post(APIClient(), LOGIN, {"email": "nurse@stafflastlogin.test", "password": hospital.password})

    assert response.status_code == 200
    assert User.objects.get(email="nurse@stafflastlogin.test").last_login is not None
