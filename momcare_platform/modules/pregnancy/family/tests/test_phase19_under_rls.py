"""Phase 19 flows as production runs them: as a NOBYPASSRLS role.

A family account belongs to no tenant, and neither does a woman before
enrolment, so no hospital session can read their account rows. The restricted
API check found revoke and accept answering 500 because of that (fixed in the
services by reading the accounts inside the bypass); these tests keep them
working under such a role.
"""

from __future__ import annotations

import pytest
from django.db import connection

from momcare_platform.core.ngo.tests.fixtures import MOTHER_PASSWORD, make_app_mother
from momcare_platform.core.users.tests.test_login_under_rls import _become_app_role
from momcare_platform.modules.pregnancy.family.emails import invite_token
from momcare_platform.modules.pregnancy.family.models import SCOPES, FamilyAccessGrant

pytestmark = pytest.mark.django_db

PASSWORD = "Family!Pass2026"


def _fresh_request() -> None:
    """In production each request is its own transaction, so no tenant variable
    survives from the one before. In a test they all share one transaction:
    forget the previous request's hospital, or a lazy read that only works
    inside a hospital session would pass here and fail live."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.current_org_id', '', true), set_config('app.current_ngo_id', '', true)")


def post(client, url, headers=None, body=None):
    _fresh_request()
    return client.post(url, data=body or {}, content_type="application/json", **(headers or {}))


def get(client, url, headers):
    _fresh_request()
    return client.get(url, **headers)


def _invite(client, headers, email):
    body = {
        "name": "Bilal Ahmed",
        "relation": "Husband",
        "email": email,
        "scopes": list(SCOPES),
        "family_access_consent": True,
    }
    response = post(client, "/api/my-family-access/", headers, body)
    assert response.status_code == 201, response.content
    return FamilyAccessGrant.objects.get(invite_email=email)


def _login(client, email, password):
    _fresh_request()
    response = client.post(
        "/api/auth/login/", data={"email": email, "password": password}, content_type="application/json"
    )
    assert response.status_code == 200, response.content[:300]
    return {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}


def test_invite_accept_read_resend_and_revoke_under_the_restricted_role(client, clinic):
    _become_app_role()
    grant = _invite(client, clinic.mother_auth, "bilal@family.test")
    accepted = post(
        client,
        "/api/family/invitations/accept/",
        None,
        {"invitation": str(grant.pk), "token": invite_token(grant), "new_password": PASSWORD},
    )
    assert accepted.status_code == 200, accepted.content[:300]
    family = _login(client, "bilal@family.test", PASSWORD)
    assert get(client, "/api/family/", family).json()["count"] == 1
    summary = get(client, f"/api/family/{grant.pk}/summary/", family)
    assert summary.status_code == 200, summary.content[:300]
    pending = _invite(client, clinic.mother_auth, "sister@family.test")
    assert post(client, f"/api/my-family-access/{pending.pk}/resend/", clinic.mother_auth).status_code == 200
    revoked = post(client, f"/api/my-family-access/{grant.pk}/revoke/", clinic.mother_auth)
    assert revoked.status_code == 200, revoked.content[:300]
    assert revoked.json()["status"] == "revoked"


def test_a_woman_before_enrolment_keeps_a_birth_plan_and_invites_family_under_the_restricted_role(client, clinic):
    make_app_mother("waiting@mother.test")
    _become_app_role()
    headers = _login(client, "waiting@mother.test", MOTHER_PASSWORD)
    _fresh_request()
    saved = client.put(
        "/api/my-birth-plan/",
        data={"planned_place": "home", "companion_name": "Ammi", "danger_signs_read": True},
        content_type="application/json",
        **headers,
    )
    assert saved.status_code == 201, saved.content[:300]
    read = get(client, "/api/my-birth-plan/", headers)
    assert read.status_code == 200 and read.json()["companion_name"] == "Ammi"
    pending = _invite(client, headers, "waiting-husband@family.test")
    assert post(client, f"/api/my-family-access/{pending.pk}/resend/", headers).status_code == 200
