"""NGO members (passwordless invites, resend, deactivate / reactivate) and
service areas (Phase 10A)."""

import pytest
from django.core import mail

from momcare_platform.core.ngo.models import NgoServiceArea
from momcare_platform.core.ngo.tests.fixtures import PASSWORD, district, make_coordinator, make_ngo, punjab, sindh
from momcare_platform.core.users.models import AuthSession, User

pytestmark = pytest.mark.django_db

MEMBERS = "/api/ngo/members/"
AREAS = "/api/ngo/service-areas/"


@pytest.fixture
def ngo(auth):
    made = make_ngo()
    made.headers = auth(made.admin.email, PASSWORD)
    return made


def invite(client, ngo, **overrides):
    body = {"email": "Sana@Hope.test", "first_name": "Sana", "last_name": "Iqbal", "role": "ngo_coordinator"}
    body.update(overrides)
    return client.post(MEMBERS, data=body, content_type="application/json", **ngo.headers)


def test_admin_invites_a_coordinator_without_a_password(client, ngo):
    response = invite(client, ngo)
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["role"] == "ngo_coordinator" and body["invite_pending"] is True
    assert body["email_sent"] is True
    member = User.objects.get(email="sana@hope.test")
    assert member.ngo_id == ngo.ngo.pk and member.organization_id is None
    assert not member.has_usable_password()
    assert "/reset-password/ngo/" in mail.outbox[-1].body
    assert "password" not in body


def test_the_invite_link_sets_the_password_and_then_signs_in(client, ngo):
    invite(client, ngo)
    link = next(line for line in mail.outbox[-1].body.splitlines() if "/reset-password/ngo/" in line)
    uid, token = link.rstrip("/").split("/")[-2:]
    response = client.post(
        "/api/auth/reset-password/",
        data={"uid": uid, "token": token, "new_password": "Coordinator!2026", "confirm_password": "Coordinator!2026"},
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    login = client.post(
        "/api/auth/login/",
        data={"email": "sana@hope.test", "password": "Coordinator!2026"},
        content_type="application/json",
    )
    assert login.status_code == 200
    assert login.json()["user"]["portal"] == "ngo"


def test_forgot_password_for_an_ngo_user_points_at_the_ngo_page(client, ngo):
    client.post("/api/auth/forgot-password/", data={"email": ngo.admin.email}, content_type="application/json")
    assert "/reset-password/ngo/" in mail.outbox[-1].body


@pytest.mark.parametrize(
    ("overrides", "code"),
    [({"email": "admin@hopefoundation.test"}, "email_in_use"), ({"role": "hospital_admin"}, None)],
)
def test_invite_refusals(client, ngo, overrides, code):
    response = invite(client, ngo, **overrides)
    assert response.status_code == 400
    if code:
        assert response.json()["code"] == code


def test_a_coordinator_cannot_manage_members_or_areas(client, ngo, auth):
    coordinator = make_coordinator(ngo.ngo, "c@hope.test")
    headers = auth(coordinator.email, PASSWORD)
    assert client.get(MEMBERS, **headers).status_code == 200
    assert (
        client.post(
            MEMBERS, data={"email": "x@y.test", "first_name": "X"}, content_type="application/json", **headers
        ).status_code
        == 403
    )
    assert client.post(f"{MEMBERS}{ngo.admin.pk}/deactivate/", **headers).status_code == 403
    assert (
        client.post(AREAS, data={"admin1": sindh().pk}, content_type="application/json", **headers).status_code == 403
    )
    assert client.get(AREAS, **headers).status_code == 200


def test_resend_deactivate_reactivate(client, ngo):
    member_id = invite(client, ngo).json()["id"]
    response = client.post(f"{MEMBERS}{member_id}/resend-invite/", **ngo.headers)
    assert response.status_code == 200 and response.json()["email_sent"] is True
    response = client.post(f"{MEMBERS}{member_id}/deactivate/", **ngo.headers)
    assert response.status_code == 200 and response.json()["is_active"] is False
    assert client.post(f"{MEMBERS}{member_id}/resend-invite/", **ngo.headers).status_code == 400
    assert client.post(f"{MEMBERS}{member_id}/deactivate/", **ngo.headers).json()["code"] == "already_deactivated"
    response = client.post(f"{MEMBERS}{member_id}/reactivate/", **ngo.headers)
    assert response.status_code == 200 and response.json()["is_active"] is True


def test_deactivation_ends_sessions(client, ngo, auth):
    coordinator = make_coordinator(ngo.ngo, "c2@hope.test")
    auth(coordinator.email, PASSWORD)
    assert AuthSession.objects.filter(user=coordinator, revoked_at__isnull=True).exists()
    response = client.post(f"{MEMBERS}{coordinator.pk}/deactivate/", **ngo.headers)
    assert response.json()["sessions_ended"] >= 1


def test_own_account_guard(client, ngo):
    response = client.post(f"{MEMBERS}{ngo.admin.pk}/deactivate/", **ngo.headers)
    assert response.status_code == 403 and response.json()["code"] == "own_account"
    second = invite(client, ngo, email="second@hope.test", role="ngo_admin").json()
    # Another admin exists, so the first one could be deactivated by the second;
    # but a lone admin never can.
    assert User.objects.get(pk=second["id"]).role.code == "ngo_admin"


def test_service_areas_add_list_remove(client, ngo):
    lahore = district("Lahore")
    response = client.post(
        AREAS, data={"admin1": punjab().pk, "admin2": lahore.pk}, content_type="application/json", **ngo.headers
    )
    assert response.status_code == 201, response.content
    assert response.json()["label"] == "Lahore, Punjab"
    dup = client.post(
        AREAS, data={"admin1": punjab().pk, "admin2": lahore.pk}, content_type="application/json", **ngo.headers
    )
    assert dup.status_code == 409
    wrong = client.post(
        AREAS, data={"admin1": sindh().pk, "admin2": lahore.pk}, content_type="application/json", **ngo.headers
    )
    assert wrong.status_code == 400
    rows = client.get(AREAS, **ngo.headers).json()["results"]
    assert len(rows) == 2  # the province-wide one from the fixture and Lahore
    area_id = response.json()["id"]
    assert client.delete(f"{AREAS}{area_id}/", **ngo.headers).status_code == 200
    assert not NgoServiceArea.objects.get(pk=area_id).is_active
    assert client.get(AREAS, **ngo.headers).json()["count"] == 1
    assert client.delete(f"{AREAS}{area_id}/", **ngo.headers).status_code == 404


def test_profile_shows_the_badge(client, ngo):
    body = client.get("/api/ngo/profile/", **ngo.headers).json()
    assert body["badge"] == "Verified by MomCare"
    assert body["province"] == "Punjab"


def test_directory_lists_verified_ngos_covering_an_area(client, make_hospital, auth):
    covering = make_ngo("Punjab Bands", band_code="PB")
    make_ngo("Sindh Bands", band_code="SB", areas=[(sindh(), None)])
    make_ngo("Pending Bands", band_code="PD", status="pending")
    lahore = district("Lahore")
    make_ngo("Lahore Only", band_code="LO", areas=[(punjab(), lahore)])
    headers = auth(make_hospital("Dir Hospital").admin.email)
    names = [r["name"] for r in client.get(f"/api/ngos/?admin1={punjab().pk}", **headers).json()["results"]]
    assert names == ["Punjab Bands"]
    names = [
        r["name"]
        for r in client.get(f"/api/ngos/?admin1={punjab().pk}&admin2={lahore.pk}", **headers).json()["results"]
    ]
    assert names == ["Lahore Only", "Punjab Bands"]
    assert covering.ngo.name in names
    assert client.get("/api/ngos/", **headers).status_code == 400
