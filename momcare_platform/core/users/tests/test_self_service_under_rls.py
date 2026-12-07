"""Changing your own account as production runs it: as a NOBYPASSRLS role.

The ``users_user`` policy shows a row only to its hospital's or NGO's session.
A woman before enrolment, a family member and a platform admin belong to
neither, so their own account row is invisible to their own session: saving it
updated no row and answered 500. It worked until Phase 1 only because an
earlier bypass leaked into the rest of the request (see test_login_under_rls).
"""

import pytest
from django.conf import settings
from django.db import connection

from momcare_platform.core.ngo.tests.fixtures import MOTHER_PASSWORD, make_app_mother
from momcare_platform.core.users.models import Role, User
from momcare_platform.core.users.tests.test_login_under_rls import _become_app_role

pytestmark = pytest.mark.django_db

NEW_PASSWORD = "A-Completely-New-Pass!2026"


def _fresh_request() -> None:
    """Each production request is its own transaction: forget the previous one's tenant."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.current_org_id', '', true), set_config('app.current_ngo_id', '', true)")


def _send(client, method, url, body, headers=None):
    _fresh_request()
    return getattr(client, method)(url, data=body, content_type="application/json", **(headers or {}))


def _login(client, email, password):
    return _send(client, "post", "/api/auth/login/", {"email": email, "password": password})


def _auth(client, email, password=MOTHER_PASSWORD):
    response = _login(client, email, password)
    assert response.status_code == 200, response.content[:300]
    return {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}


def _tenantless_account(kind: str) -> str:
    email = f"{kind}@tenantless.test"
    if kind == settings.ROLE_PATIENT:
        make_app_mother(email)
    else:
        role, _ = Role.objects.get_or_create(code=kind, defaults={"name": kind})
        User.objects.create_user(
            email=email,
            password=MOTHER_PASSWORD,
            first_name="No",
            last_name="Tenant",
            role=role,
            is_email_verified=True,
        )
    account = User.objects.get(email=email)
    assert account.organization_id is None
    assert account.ngo_id is None
    return email


TENANTLESS = [settings.ROLE_PATIENT, settings.ROLE_FAMILY_MEMBER, settings.ROLE_PLATFORM_ADMIN]


@pytest.mark.parametrize("kind", TENANTLESS)
def test_an_account_without_a_tenant_changes_its_language(client, kind):
    email = _tenantless_account(kind)
    _become_app_role()
    headers = _auth(client, email)

    response = _send(client, "patch", "/api/auth/me/", {"language": "ur"}, headers)

    assert response.status_code == 200, response.content[:300]
    _fresh_request()
    assert client.get("/api/auth/me/", **headers).json()["language"] == "ur"


@pytest.mark.parametrize("kind", TENANTLESS)
def test_an_account_without_a_tenant_changes_its_password(client, kind):
    email = _tenantless_account(kind)
    _become_app_role()
    headers = _auth(client, email)

    response = _send(
        client,
        "post",
        "/api/auth/password/change/",
        {"current_password": MOTHER_PASSWORD, "new_password": NEW_PASSWORD},
        headers,
    )

    assert response.status_code == 200, response.content[:300]
    assert _login(client, email, MOTHER_PASSWORD).status_code == 401
    assert _login(client, email, NEW_PASSWORD).status_code == 200


def test_a_woman_before_enrolment_completes_her_profile(client):
    email = _tenantless_account(settings.ROLE_PATIENT)
    _become_app_role()
    headers = _auth(client, email)

    response = _send(
        client,
        "patch",
        "/api/my-profile/",
        {
            "first_name": "Zara",
            "phone": "03014567890",
            "date_of_birth": "1996-04-12",
            "blood_group": "O+",
            "emergency_contact_name": "Bilal Ahmed",
            "emergency_contact_phone": "03007654321",
            "emergency_contact_relation": "Husband",
            "emergency_contact_email": "bilal@example.test",
        },
        headers,
    )

    assert response.status_code == 200, response.content[:300]
    _fresh_request()
    saved = client.get("/api/my-profile/", **headers).json()
    assert saved["first_name"] == "Zara"
    assert saved["date_of_birth"] == "1996-04-12"
    assert saved["emergency_contact_name"] == "Bilal Ahmed"


def test_a_woman_before_enrolment_manages_her_emergency_contacts(client):
    email = _tenantless_account(settings.ROLE_PATIENT)
    _become_app_role()
    headers = _auth(client, email)
    url = "/api/my-emergency-contacts/"
    contacts = [
        _send(client, "post", url, {"name": name, "relation": "Family", "phone": phone}, headers)
        for name, phone in (("Bilal Ahmed", "03007654321"), ("Sana Ahmed", "03007654322"))
    ]
    assert [c.status_code for c in contacts] == [201, 201], contacts[0].content[:300]
    first, second = (c.json()["id"] for c in contacts)

    edited = _send(client, "patch", f"{url}{second}/", {"relation": "Sister", "is_primary": True}, headers)
    assert edited.status_code == 200, edited.content[:300]
    assert _send(client, "delete", f"{url}{first}/", None, headers).status_code == 204
    # Her profile form edits the same primary contact.
    profile = _send(client, "patch", "/api/my-profile/", {"emergency_contact_name": "Sana Bibi"}, headers)
    assert profile.status_code == 200, profile.content[:300]

    _fresh_request()
    assert "Sana Bibi" in client.get(url, **headers).content.decode()
    assert "Bilal" not in client.get(url, **headers).content.decode()
