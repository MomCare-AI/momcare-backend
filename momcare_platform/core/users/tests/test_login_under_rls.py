"""Sign-in and refresh as production runs them: as a NOBYPASSRLS role.

The local and test databases connect as one BYPASSRLS role, so RLS is not
exercised by ordinary tests. Production's DATABASE_URL is the restricted
momcare_app role. Sign-in reads the user's hospital to apply the review gate;
until 2 Dec 2026 that read happened outside bypass_rls(), and only worked
because an earlier bypass leaked into the rest of the request -- the leak
Phase 1 fixed. With the leak gone, every hospital sign-in answered 500 under
the restricted role. These tests sign in under such a role.
"""

import uuid

import pytest
from django.conf import settings
from django.db import connection

from momcare_platform.conftest import DEFAULT_PASSWORD

pytestmark = pytest.mark.django_db


def _become_app_role() -> None:
    role = f"login_app_{uuid.uuid4().hex[:10]}"
    with connection.cursor() as cursor:
        cursor.execute(f'CREATE ROLE "{role}" NOLOGIN NOBYPASSRLS')
        cursor.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
        cursor.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"')
        cursor.execute(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO "{role}"')
        cursor.execute(f'SET LOCAL ROLE "{role}"')
        cursor.execute("SELECT set_config('app.rls_bypass', '', true)")


def _login(client, email):
    return client.post(
        "/api/auth/login/",
        data={"email": email, "password": DEFAULT_PASSWORD},
        content_type="application/json",
    )


def test_hospital_admin_signs_in_under_the_restricted_role(client, make_hospital):
    hospital = make_hospital("RLS Login Hospital")
    _become_app_role()

    response = _login(client, hospital.admin.email)

    assert response.status_code == 200, response.content[:300]
    assert response.json()["access"]


def test_clinician_signs_in_and_uses_the_api_under_the_restricted_role(client, make_hospital, make_staff):
    hospital = make_hospital("RLS Login Clinic")
    make_staff(hospital.org, settings.ROLE_PROVIDER, "doc@rlslogin.test")
    _become_app_role()

    response = _login(client, "doc@rlslogin.test")
    assert response.status_code == 200, response.content[:300]

    me = client.get("/api/auth/me/", HTTP_AUTHORIZATION=f"Bearer {response.json()['access']}")
    assert me.status_code == 200, me.content[:300]


def test_last_sign_in_is_recorded_under_the_restricted_role(client, make_hospital):
    """Under the production role no tenant is set at sign-in, so an ordinary
    update of the account matches zero rows and fails silently. Fault-injected:
    taking ``bypass_rls()`` off the update in ``_record_last_login`` leaves
    ``last_login`` empty and this fails."""
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    hospital = make_hospital("RLS Last Login Hospital")
    _become_app_role()

    assert _login(client, hospital.admin.email).status_code == 200

    with bypass_rls():
        assert User.objects.get(pk=hospital.admin.pk).last_login is not None


def test_a_suspended_hospital_is_still_refused_under_the_restricted_role(client, make_hospital):
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    hospital = make_hospital("RLS Suspended Hospital", status=Organization.STATUS_SUSPENDED)
    _become_app_role()

    response = _login(client, hospital.admin.email)

    assert response.status_code == 403, response.content[:300]


def test_hospital_admin_invites_staff_under_the_restricted_role(client, make_hospital):
    # The invite inserted the account first and assigned its hospital after;
    # the users_user policy refuses that insert under the production role.
    from momcare_platform.core.locations.services import ensure_default_location  # noqa: PLC0415

    hospital = make_hospital("RLS Invite Hospital")
    location = ensure_default_location(hospital.org)
    _become_app_role()
    login = _login(client, hospital.admin.email)
    assert login.status_code == 200, login.content[:300]

    response = client.post(
        "/api/staff/",
        data={
            "email": "new.nurse@rlsinvite.test",
            "first_name": "Sana",
            "last_name": "Malik",
            "role_code": settings.ROLE_NURSE,
            "locations": [str(location.id)],
        },
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {login.json()['access']}",
    )

    assert response.status_code == 201, response.content[:300]
