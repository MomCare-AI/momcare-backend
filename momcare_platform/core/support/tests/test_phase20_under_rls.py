"""Phase 20 flows as production runs them: as a NOBYPASSRLS role.

The support desk crosses tenants by design -- a hospital's or an NGO's request
read and answered by platform admins whose accounts belong to no tenant -- so
these run the requester and console sides under a role row-level security
binds, and check the database itself keeps an internal note away from the
tenant and one tenant's tickets away from another.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.conf import settings
from django.db import connection

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import PASSWORD as NGO_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import make_ngo
from momcare_platform.core.users.models import Role, User
from momcare_platform.core.users.tests.test_login_under_rls import _become_app_role

pytestmark = pytest.mark.django_db

BODY = {
    "subject": "Report export fails",
    "category": "bug",
    "body": "The export never finishes.",
    "confirm_no_patient_details": True,
}


def _fresh_request() -> None:
    """Each production request is its own transaction: forget the previous
    request's tenant, as the Phase 19 restricted tests do."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.current_org_id', '', true), set_config('app.current_ngo_id', '', true)")


def _login(client, email, password=DEFAULT_PASSWORD):
    _fresh_request()
    response = client.post(
        "/api/auth/login/", data={"email": email, "password": password}, content_type="application/json"
    )
    assert response.status_code == 200, response.content[:300]
    return {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}


def call(client, method, url, headers, body=None):
    _fresh_request()
    if method == "get":
        return client.get(url, **headers)
    return client.post(url, data=body or {}, content_type="application/json", **headers)


@pytest.fixture
def people(make_hospital, make_staff):
    a = make_hospital("RLS Desk Hospital")
    nurse = make_staff(a.org, settings.ROLE_NURSE, "rls-nurse@desk.test")
    hope = make_ngo("RLS Desk Foundation")
    User.objects.create_user(
        email="rls-root@desk.test",
        password=DEFAULT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )
    return SimpleNamespace(a=a, nurse=nurse, hope=hope)


def _count(sql, *, org=None, ngo=None) -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT set_config('app.current_org_id', %s, true), set_config('app.current_ngo_id', %s, true), "
            "set_config('app.rls_bypass', '', true)",
            [str(org or ""), str(ngo or "")],
        )
        cursor.execute(sql)
        return cursor.fetchone()[0]


def test_the_desk_works_and_isolates_under_the_restricted_role(client, people):
    _become_app_role()
    nurse = _login(client, "rls-nurse@desk.test")
    admin = _login(client, people.a.admin.email)
    ngo_admin = _login(client, people.hope.admin.email, NGO_PASSWORD)
    root = _login(client, "rls-root@desk.test")

    opened = call(client, "post", "/api/support/tickets/", nurse, BODY)
    assert opened.status_code == 201, opened.content[:300]  # notifying the platform admins reads them under the bypass
    tid = opened.json()["id"]
    ngo_opened = call(client, "post", "/api/support/tickets/", ngo_admin, {**BODY, "category": "account"})
    assert ngo_opened.status_code == 201, ngo_opened.content[:300]

    assert call(client, "get", "/api/platform-admin/support/tickets/", root, None).json()["count"] == 2
    note = call(
        client,
        "post",
        f"/api/platform-admin/support/tickets/{tid}/messages/",
        root,
        {"body": "Internal.", "is_internal": True},
    )
    assert note.status_code == 201, note.content[:300]
    reply = call(
        client, "post", f"/api/platform-admin/support/tickets/{tid}/messages/", root, {"body": "Try again now."}
    )
    assert reply.status_code == 201, reply.content[:300]  # tells the requester in-app and by email

    mine = call(client, "get", f"/api/support/tickets/{tid}/", nurse, None)
    assert mine.status_code == 200, mine.content[:300]
    assert [m["body"] for m in mine.json()["messages"]] == [BODY["body"], "Try again now."]
    assert call(client, "get", "/api/support/tickets/", admin, None).json()["count"] == 1
    assert call(client, "get", f"/api/support/tickets/{tid}/", ngo_admin, None).status_code == 404
    feed = call(client, "get", "/api/notifications/", nurse, None).json()
    assert any(n["notification_type"] == "support_ticket_updated" for n in feed["results"])
    platform_feed = call(client, "get", "/api/platform-admin/notifications/", root, None).json()
    assert platform_feed["count"] == 2

    # The database itself: a tenant sees its own tickets only, and never an internal note.
    org, ngo = people.a.org.pk, people.hope.ngo.pk
    assert _count("SELECT count(*) FROM support_supportticket") == 0
    assert _count("SELECT count(*) FROM support_supportticket", org=org) == 1
    assert _count("SELECT count(*) FROM support_supportticket", ngo=ngo) == 1
    assert _count("SELECT count(*) FROM support_supportmessage", org=org) == 2  # opening message + reply
    assert _count("SELECT count(*) FROM support_supportmessage WHERE is_internal", org=org) == 0
    assert _count("SELECT count(*) FROM support_supportmessage", ngo=ngo) == 1
