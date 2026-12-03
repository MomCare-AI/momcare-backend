"""Phase 16 role plumbing (design X4) and sign-in event recording (A6/X11).

- every role maps to exactly one portal; an unmapped role fails closed (no
  token, 403 ``role_not_supported``) instead of opening the hospital portal;
- the two new app-only roles are seeded, open no existing permission, and
  their emails open the app;
- ``AuthEvent`` rows are written by login / refresh / two-factor / sign-out /
  password flows, never holding the email address or a full IP address;
  platform-only and append-only in the database; pruned after 90 days.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core import mail
from django.core.management import call_command
from django.db import connection, transaction
from django.test import RequestFactory
from django.utils import timezone

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.common.links import opens_app
from momcare_platform.core.common.permissions import (
    NGO_ROLE_CODES,
    NGO_TENANT_ROLE_CODES,
    IsNgoFieldStaff,
    IsNgoMember,
)
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.users import auth_events
from momcare_platform.core.users.models import AuthEvent, Role, User
from momcare_platform.core.users.passwords import send_reset_link
from momcare_platform.core.users.portals import PORTAL_BY_ROLE, UnknownRole, portal_for

pytestmark = pytest.mark.django_db

LOGIN = "/api/auth/login/"


def login(client, email, password=DEFAULT_PASSWORD, **extra):
    return client.post(LOGIN, data={"email": email, "password": password}, content_type="application/json", **extra)


def events(kind=None):
    with bypass_rls():
        rows = AuthEvent.objects.all() if kind is None else AuthEvent.objects.filter(kind=kind)
        return list(rows.order_by("created_at"))


# ── Portals ──────────────────────────────────────────────────────────────────


def test_every_seeded_role_has_exactly_one_portal():
    codes = set(Role.objects.values_list("code", flat=True))
    assert codes == set(PORTAL_BY_ROLE), "a role without a portal decision (or a decision for no role)"
    for code in codes:
        user = SimpleNamespace(role=SimpleNamespace(code=code), is_superuser=False, organization_id=None)
        assert portal_for(user)


def test_the_two_new_roles_are_seeded_with_their_own_portals():
    field = SimpleNamespace(role=SimpleNamespace(code="ngo_field_worker"), is_superuser=False, organization_id=None)
    family = SimpleNamespace(role=SimpleNamespace(code="family_member"), is_superuser=False, organization_id=None)
    assert portal_for(field) == "ngo_field_app"
    assert portal_for(family) == "family_app"


def test_an_unmapped_role_fails_closed_at_login_and_me(client):
    Role.objects.create(code="dietitian", name="Dietitian")
    user = User.objects.create_user(
        email="diet@momcare.test", password=DEFAULT_PASSWORD, role=Role.objects.get(code="dietitian")
    )
    with pytest.raises(UnknownRole):
        portal_for(user)
    response = login(client, user.email)
    assert response.status_code == 403
    assert response.json()["code"] == "role_not_supported" and "access" not in response.json()
    # A token minted some other way still opens nothing.
    from momcare_platform.core.common.jwt_auth import issue_tokens_for  # noqa: PLC0415

    token = issue_tokens_for(user).access_token
    me = client.get("/api/auth/me/", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert me.status_code == 403 and me.json()["code"] == "role_not_supported"
    assert [e.reason for e in events(AuthEvent.KIND_LOGIN_FAILED)] == ["role_not_supported"]


def test_an_account_with_no_role_fails_closed_too(client):
    User.objects.create_user(email="norole@momcare.test", password=DEFAULT_PASSWORD)
    assert login(client, "norole@momcare.test").json()["code"] == "role_not_supported"


def test_existing_roles_keep_their_portals(client, make_hospital, make_staff):
    hospital = make_hospital("Portal Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@portal.test")
    assert login(client, nurse.email).json()["user"]["portal"] == "hospital"
    assert login(client, hospital.admin.email).json()["user"]["portal"] == "hospital"


def test_a_field_worker_is_an_ngo_person_but_not_an_ngo_portal_member():
    assert "ngo_field_worker" not in NGO_ROLE_CODES
    assert NGO_TENANT_ROLE_CODES == NGO_ROLE_CODES | {"ngo_field_worker"}
    request = SimpleNamespace(
        user=SimpleNamespace(is_authenticated=True, role=SimpleNamespace(code="ngo_field_worker"), ngo_id="x")
    )
    assert IsNgoMember().has_permission(request, None) is False
    assert IsNgoFieldStaff().has_permission(request, None) is True
    request.user.ngo_id = None
    assert IsNgoFieldStaff().has_permission(request, None) is False


def test_app_only_accounts_emails_open_the_app(settings):
    settings.MOMCARE_MOBILE_APP_LINK_BASE = "momcare://"
    for code, expected in (
        ("patient", True),
        ("family_member", True),
        ("ngo_field_worker", True),
        ("provider", False),
        ("ngo_admin", False),
        ("hospital_admin", False),
    ):
        assert opens_app(SimpleNamespace(role=SimpleNamespace(code=code))) is expected, code
    relative = User.objects.create_user(
        email="relative@app.test", password=None, role=Role.objects.get(code="family_member")
    )
    mail.outbox.clear()
    send_reset_link(relative)
    assert "momcare://reset-password?" in mail.outbox[-1].body


# ── Auth events ──────────────────────────────────────────────────────────────


@pytest.fixture
def nurse(make_hospital, make_staff):
    hospital = make_hospital("Event Hospital")
    return make_staff(hospital.org, settings.ROLE_NURSE, "nurse@events.test")


def _no_email_anywhere(event, email):
    for field in ("email_hash", "role", "portal", "client_type", "ip_prefix", "reason", "kind"):
        assert email not in getattr(event, field)


def test_a_sign_in_writes_one_event_without_the_address(client, nurse):
    response = login(client, nurse.email, REMOTE_ADDR="203.0.113.77")
    assert response.status_code == 200
    (event,) = events(AuthEvent.KIND_LOGIN_SUCCEEDED)
    assert event.user_id == nurse.pk and event.role == "nurse" and event.portal == "hospital"
    assert event.client_type == "web" and event.ip_prefix == "203.0.113.0/24"
    assert len(event.email_hash) == 64 and event.email_hash == auth_events.email_hash(nurse.email.upper())
    _no_email_anywhere(event, nurse.email)


def test_a_failed_sign_in_is_recorded_for_the_account_and_for_an_unknown_address(client, nurse):
    login(client, nurse.email, "wrong-Password1")
    login(client, "nobody@nowhere.test", "wrong-Password1")
    known, unknown = events(AuthEvent.KIND_LOGIN_FAILED)
    assert known.user_id == nurse.pk and known.reason == "invalid_credentials"
    assert unknown.user_id is None and unknown.email_hash == auth_events.email_hash("nobody@nowhere.test")
    _no_email_anywhere(unknown, "nobody@nowhere.test")


def test_a_locked_out_account_is_recorded(client, nurse, settings):
    settings.LOGIN_FAILURE_LIMIT = 2
    login(client, nurse.email, "wrong-Password1")
    login(client, nurse.email, "wrong-Password1")
    assert login(client, nurse.email).status_code == 429
    (event,) = events(AuthEvent.KIND_LOGIN_LOCKED_OUT)
    assert event.user_id == nurse.pk


def test_password_flows_and_sign_out_are_recorded(client, nurse):
    access = login(client, nurse.email).json()["access"]
    headers = {"HTTP_AUTHORIZATION": f"Bearer {access}"}
    client.post("/api/auth/logout/", **headers)
    assert [e.reason for e in events(AuthEvent.KIND_SESSION_REVOKED)] == ["logout"]

    client.post("/api/auth/forgot-password/", data={"email": nurse.email}, content_type="application/json")
    client.post("/api/auth/forgot-password/", data={"email": "ghost@x.test"}, content_type="application/json")
    requested = events(AuthEvent.KIND_PASSWORD_RESET_REQUESTED)
    assert [e.user_id for e in requested] == [nurse.pk, None]

    access = login(client, nurse.email).json()["access"]
    response = client.post(
        "/api/auth/password/change/",
        data={"current_password": DEFAULT_PASSWORD, "new_password": "BrandNew!2027x"},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {access}",
    )
    assert response.status_code == 200, response.content
    assert [e.reason for e in events(AuthEvent.KIND_PASSWORD_CHANGED)] == ["changed"]


def test_a_replayed_refresh_token_is_recorded(client, nurse):
    mobile = {"HTTP_X_CLIENT_TYPE": "mobile"}
    first = login(client, nurse.email, **mobile).json()["refresh"]
    second = client.post(
        "/api/auth/refresh/", data={"refresh": first}, content_type="application/json", **mobile
    ).json()["refresh"]
    assert second
    replay = client.post("/api/auth/refresh/", data={"refresh": first}, content_type="application/json", **mobile)
    assert replay.status_code in (401, 403)  # DRF answers 403 on a view without an auth header scheme
    (event,) = events(AuthEvent.KIND_REFRESH_REPLAY)
    assert event.client_type == "mobile"


def test_ipv6_is_cut_to_a_48_prefix_and_garbage_to_nothing():
    factory = RequestFactory()
    assert auth_events.ip_prefix(factory.get("/", REMOTE_ADDR="2001:db8:85a3:8d3:1319:8a2e:370:7348")) == (
        "2001:db8:85a3::/48"
    )
    assert auth_events.ip_prefix(factory.get("/", REMOTE_ADDR="not-an-ip")) == ""


def test_auth_events_are_append_only_in_the_database(nurse):
    auth_events.record(AuthEvent.KIND_LOGIN_FAILED, user=nurse, reason="test")
    refused = False
    try:
        with transaction.atomic(), bypass_rls(), connection.cursor() as cursor:
            cursor.execute("UPDATE users_authevent SET reason = 'rewritten'")
    except Exception:  # noqa: BLE001 - the trigger's error
        refused = True
    assert refused
    assert events()[0].reason == "test"


def test_prune_removes_only_events_older_than_the_retention(nurse):
    long_ago = timezone.now() - timedelta(days=91)
    with patch("django.utils.timezone.now", return_value=long_ago):
        auth_events.record(AuthEvent.KIND_LOGIN_FAILED, user=nurse, reason="old")
    auth_events.record(AuthEvent.KIND_LOGIN_FAILED, user=nurse, reason="new")
    call_command("prune_auth_events", "--dry-run")
    assert len(events()) == 2
    call_command("prune_auth_events")
    assert [e.reason for e in events()] == ["new"]
