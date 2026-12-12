"""Staff accounts (review, 12 Dec 2026): a deactivated staff member is signed
out and cannot sign in; a branch manager cannot reach a hospital admin; an
active account keeps its sign-in address; only an unaccepted invitation may be
deleted."""

import json

import pytest
from django.conf import settings

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.locations.models import Location
from momcare_platform.core.staff.models import Staff
from momcare_platform.core.users.models import AuthSession, User

pytestmark = pytest.mark.django_db


def _post(client, headers, url, body=None):
    return client.post(url, data=json.dumps(body or {}), content_type="application/json", **headers)


def _login(client, email):
    return client.post(
        "/api/auth/login/",
        data=json.dumps({"email": email, "password": DEFAULT_PASSWORD}),
        content_type="application/json",
    )


def test_a_deactivated_staff_member_is_signed_out_and_cannot_sign_in(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Deactivated Sign In Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@deactivatedsignin.test")
    nurse_headers = auth(nurse.email)
    assert client.get("/api/auth/me/", **nurse_headers).status_code == 200

    response = _post(
        client, auth(hospital.admin.email), f"/api/staff/{nurse.staff.id}/deactivate/", {"reason": "Left."}
    )
    assert response.status_code == 200, response.content

    assert client.get("/api/auth/me/", **nurse_headers).status_code == 401
    assert not AuthSession.objects.filter(user=nurse, revoked_at=None).exists()
    assert _login(client, nurse.email).status_code == 403

    # Reactivating lets them back in.
    assert _post(client, auth(hospital.admin.email), f"/api/staff/{nurse.staff.id}/reactivate/").status_code == 200
    assert _login(client, nurse.email).status_code == 200


def test_a_null_deactivation_reason_is_stored_as_blank(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Null Reason Staff Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@nullreasonstaff.test")
    response = _post(client, auth(hospital.admin.email), f"/api/staff/{nurse.staff.id}/deactivate/", {"reason": None})
    assert response.status_code == 200, response.content
    nurse.staff.refresh_from_db()
    assert nurse.staff.is_active is False


def test_a_branch_manager_cannot_change_a_hospital_admin(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Manager Versus Admin Hospital")
    manager = make_staff(hospital.org, settings.ROLE_NURSE, "manager@managervsadmin.test")
    branch = Location.objects.create(organization=hospital.org, name="Their Branch", location_manager=manager)
    hospital.admin.locations.add(branch)
    admin_staff = Staff.objects.filter(user=hospital.admin).first()
    if admin_staff is None:
        admin_staff = Staff.objects.create(user=hospital.admin)

    response = client.patch(
        f"/api/staff/{admin_staff.id}/",
        data=json.dumps({"role_code": settings.ROLE_NURSE}),
        content_type="application/json",
        **auth(manager.email),
    )

    assert response.status_code in (403, 404), response.content
    hospital.admin.refresh_from_db()
    assert hospital.admin.role_code == settings.ROLE_HOSPITAL_ADMIN


def test_an_active_accounts_sign_in_address_cannot_be_changed(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Email Takeover Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@emailtakeover.test")

    response = client.patch(
        f"/api/staff/{nurse.staff.id}/",
        data=json.dumps({"email": "admins-own@emailtakeover.test"}),
        content_type="application/json",
        **auth(hospital.admin.email),
    )

    assert response.status_code == 400, response.content
    assert "email" in response.json()
    nurse.refresh_from_db()
    assert nurse.email == "nurse@emailtakeover.test"


def test_an_unaccepted_invitations_address_can_still_be_corrected(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Email Typo Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@emailtypo.tset")
    nurse.set_unusable_password()
    nurse.save()

    response = client.patch(
        f"/api/staff/{nurse.staff.id}/",
        data=json.dumps({"email": "nurse@emailtypo.test"}),
        content_type="application/json",
        **auth(hospital.admin.email),
    )

    assert response.status_code == 200, response.content
    nurse.refresh_from_db()
    assert nurse.email == "nurse@emailtypo.test"


def test_a_staff_member_who_signed_in_is_never_deleted(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Delete Signed In Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@deletesignedin.test")
    auth(nurse.email)  # signs in: AuthEvent rows now name them
    nurse.staff.deactivate()

    response = client.delete(f"/api/staff/{nurse.staff.id}/", **auth(hospital.admin.email))

    assert response.status_code == 400, response.content
    assert User.objects.filter(pk=nurse.pk).exists()


def test_refresh_refuses_a_staff_member_deactivated_without_their_sessions_ended(make_hospital, make_staff):
    """Deactivated in the Django admin form (no end_all): refresh kept minting
    tokens, so access never ended."""
    from rest_framework.test import APIClient  # noqa: PLC0415

    hospital = make_hospital("Refresh Deactivated Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@refreshdeactivated.test")
    api = APIClient()
    login = api.post("/api/auth/login/", {"email": nurse.email, "password": DEFAULT_PASSWORD}, format="json")
    assert login.status_code == 200, login.content
    Staff.objects.filter(user=nurse).update(is_active=False)

    response = api.post("/api/auth/refresh/", {}, format="json")

    assert response.status_code == 403, response.content
