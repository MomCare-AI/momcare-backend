"""Review batch 64: family access.

* An invitation and a withdrawal of her ``family_access`` consent serialise on
  her account row: the invitation takes it before reading her consent and the
  withdrawal before collecting her grants (an invitation that read "granted"
  before a withdrawal committed was created after it and revived on a later
  re-grant).
* A family account suspended since its invitation cannot accept the link.
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from momcare_platform.core.patients.models import PatientConsent
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.family.models import FamilyAccessGrant
from momcare_platform.modules.pregnancy.family.tests.test_phase19_family import accept, invite

pytestmark = pytest.mark.django_db

USERS = User._meta.db_table
CONSENTS = PatientConsent._meta.db_table
GRANTS = FamilyAccessGrant._meta.db_table


def _first(queries, *needles) -> int:
    for index, query in enumerate(queries):
        if all(needle in query["sql"] for needle in needles):
            return index
    raise AssertionError(f"no query with {needles}")


def test_an_invitation_locks_her_account_before_reading_her_consent(client, clinic):
    with CaptureQueriesContext(connection) as captured:
        assert invite(client, clinic.mother_auth).status_code == 201
    queries = captured.captured_queries
    assert _first(queries, f'"{USERS}"', "FOR UPDATE") < _first(queries, f'"{CONSENTS}"')


def test_a_withdrawal_locks_her_account_before_collecting_her_grants(client, clinic):
    assert invite(client, clinic.mother_auth).status_code == 201
    with CaptureQueriesContext(connection) as captured:
        response = client.put(
            "/api/my-consents/family_access/",
            data={"status": "withdrawn"},
            content_type="application/json",
            **clinic.mother_auth,
        )
    assert response.status_code == 200
    queries = captured.captured_queries
    assert _first(queries, f'"{USERS}"', "FOR UPDATE") < _first(queries, f'"{GRANTS}"')
    assert FamilyAccessGrant.objects.get().status == "revoked"


def test_a_suspended_family_account_cannot_accept(client, clinic):
    assert invite(client, clinic.mother_auth).status_code == 201
    grant = FamilyAccessGrant.objects.get()
    User.objects.filter(pk=grant.family_user_id).update(is_active=False)
    refused = accept(client, grant)
    assert refused.status_code == 404 and refused.json()["code"] == "invalid_invitation"
    grant.refresh_from_db()
    assert grant.status == "pending"
    assert not User.objects.get(pk=grant.family_user_id).has_usable_password()


def test_an_active_family_account_still_accepts(client, clinic):
    assert invite(client, clinic.mother_auth).status_code == 201
    assert accept(client, FamilyAccessGrant.objects.get()).status_code == 200
