"""Phase 9: user governance from the console -- identity fields only, and no
action ever sets a password."""

from __future__ import annotations

import pytest
from django.conf import settings
from django.core import mail

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.platform_admin.tests.conftest import CONSOLE, post
from momcare_platform.core.users.models import AuthSession, Role, User

pytestmark = pytest.mark.django_db

IDENTITY_FIELDS = {
    "id",
    "email",
    "first_name",
    "last_name",
    "full_name",
    "role_code",
    "role_name",
    "organization_id",
    "organization_name",
    "is_active",
    "last_login",
    "created_at",
}


def act(client, root, user, action, reason=""):
    return post(client, f"{CONSOLE}/users/{user.pk}/{action}/", root, {"reason": reason})


def test_search_across_hospitals_returns_identity_fields_only(client, root, two_hospitals, make_hospital):
    other = make_hospital("Other Tenant")
    body = client.get(f"{CONSOLE}/users/?search=admin@", **root).json()
    emails = {row["email"] for row in body["results"]}
    assert {two_hospitals.live.admin.email, other.admin.email} <= emails
    for row in body["results"]:
        assert set(row) == IDENTITY_FIELDS

    body = client.get(f"{CONSOLE}/users/?role=nurse", **root).json()
    assert [row["email"] for row in body["results"]] == ["nurse@live.test"]
    assert body["results"][0]["organization_name"] == "Live Maternity"
    body = client.get(f"{CONSOLE}/users/?organization={other.org.pk}", **root).json()
    assert [row["email"] for row in body["results"]] == [other.admin.email]


def test_suspend_needs_a_reason_and_locks_the_account_out_at_once(client, root, two_hospitals, auth):
    nurse = two_hospitals.nurse
    headers = auth(nurse.email)

    response = act(client, root, nurse, "suspend")
    assert response.status_code == 400
    assert response.json()["code"] == "reason_required"

    response = act(client, root, nurse, "suspend", reason="Left the hospital; account misused.")
    assert response.status_code == 200, response.content
    assert response.json()["is_active"] is False
    assert response.json()["sessions_ended"] == 1
    assert client.get("/api/auth/me/", **headers).status_code == 401
    login = client.post(
        "/api/auth/login/", data={"email": nurse.email, "password": DEFAULT_PASSWORD}, content_type="application/json"
    )
    assert login.status_code in (401, 403)
    assert AuthSession.objects.get(user=nurse).revoked_reason == AuthSession.REVOKED_ACCOUNT_SUSPENDED

    assert act(client, root, nurse, "suspend", reason="again").json()["code"] == "already_suspended"
    response = act(client, root, nurse, "reactivate")
    assert response.status_code == 200
    assert response.json()["is_active"] is True
    assert (
        client.post(
            "/api/auth/login/",
            data={"email": nurse.email, "password": DEFAULT_PASSWORD},
            content_type="application/json",
        ).status_code
        == 200
    )
    actions = list(PlatformAuditLog.objects.filter(target_id=str(nurse.pk)).values_list("action", flat=True))
    assert sorted(actions) == ["user.reactivate", "user.suspend"]


def test_force_password_reset_emails_a_link_and_never_touches_the_password(client, root, two_hospitals, auth):
    provider = two_hospitals.provider
    headers = auth(provider.email)
    password_hash = User.objects.get(pk=provider.pk).password
    mail.outbox.clear()

    response = act(client, root, provider, "force-password-reset", reason="Reported phishing email.")

    assert response.status_code == 200
    assert response.json()["email_sent"] is True
    assert response.json()["sessions_ended"] == 1
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [provider.email]
    assert "/reset-password/" in mail.outbox[0].body
    # The password is exactly what it was: the owner chooses the new one.
    assert User.objects.get(pk=provider.pk).password == password_hash
    assert client.get("/api/auth/me/", **headers).status_code == 401


def test_revoke_sessions_signs_the_account_out(client, root, two_hospitals, auth):
    headers = auth(two_hospitals.care_manager.email)
    response = act(client, root, two_hospitals.care_manager, "revoke-sessions")
    assert response.status_code == 200
    assert response.json()["sessions_ended"] == 1
    assert client.get("/api/auth/me/", **headers).status_code == 401


@pytest.mark.parametrize("action", ["suspend", "reactivate", "force-password-reset", "revoke-sessions"])
def test_platform_admins_cannot_act_on_themselves_or_each_other(client, root, platform_admin, action):
    other = User.objects.create_user(
        email="second-root@momcare.test",
        password=DEFAULT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
    )
    superuser = User.objects.create_superuser(email="super@momcare.test", password=DEFAULT_PASSWORD)

    own = act(client, root, platform_admin, action, reason="test")
    assert own.status_code == 403
    assert own.json()["code"] == "own_account"
    for target in (other, superuser):
        response = act(client, root, target, action, reason="test")
        assert response.status_code == 403
        assert response.json()["code"] == "protected_account"
        target.refresh_from_db()
        assert target.is_active is True
    assert not PlatformAuditLog.objects.exists()


def test_unknown_account_is_404(client, root):
    assert client.get(f"{CONSOLE}/users/00000000-0000-0000-0000-000000000000/", **root).status_code == 404


def test_detail_shows_sessions_and_two_factor_state(client, root, two_hospitals, auth):
    auth(two_hospitals.nurse.email)
    body = client.get(f"{CONSOLE}/users/{two_hospitals.nurse.pk}/", **root).json()
    assert body["active_sessions"] == 1
    assert body["mfa_enabled"] is False
    assert body["is_platform_admin"] is False
