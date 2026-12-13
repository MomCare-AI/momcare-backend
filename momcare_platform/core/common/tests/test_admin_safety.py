"""The Django admin keeps the record rules (12 Dec 2026 review): nothing that
must only change through a service is a form field, and nothing is erased."""

import pytest
from django.apps import apps
from django.contrib import admin
from django.test import RequestFactory

from momcare_platform.core.locations.models import Location
from momcare_platform.core.ngo.models import NgoInfoRequest
from momcare_platform.core.organization.models import OrganizationDeactivationRequest
from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.core.staff.models import Staff
from momcare_platform.core.users.models import Role, User

# core never imports modules (import-linter): the band models by their app label.
Device = apps.get_model("monitoring", "Device")
DeviceModel = apps.get_model("monitoring", "DeviceModel")
RiskAssessment = apps.get_model("monitoring", "RiskAssessment")

pytestmark = pytest.mark.django_db


@pytest.fixture
def request_as_admin(admin_user):
    request = RequestFactory().get("/admin/")
    request.user = admin_user
    return request


def _admin(model):
    return admin.site._registry[model]


@pytest.mark.parametrize("model", [User, Staff, Role, Device, DeviceModel])
def test_these_are_never_erased_from_the_admin(model, request_as_admin):
    assert _admin(model).has_delete_permission(request_as_admin) is False


def test_a_patient_never_changes_hospital_from_the_admin(request_as_admin):
    """Her branch moving fired the database's cascade for readings and alerts
    only: a record split across two hospitals with no transfer."""
    fields = _admin(Patient).get_readonly_fields(request_as_admin, Patient())
    assert {"location", "organization", "user", "emergency_contact_phone"} <= set(fields)


def test_an_episode_never_ends_or_starts_from_the_admin(request_as_admin):
    pregnancy_admin = _admin(Pregnancy)
    assert pregnancy_admin.has_add_permission(request_as_admin) is False
    assert {"status", "patient", "watch_until", "discharged_at"} <= set(
        pregnancy_admin.get_readonly_fields(request_as_admin, Pregnancy())
    )
    [inline] = [i for i in _admin(Patient).get_inline_instances(request_as_admin, Patient())]
    assert inline.has_add_permission(request_as_admin, Patient()) is False
    assert "status" in inline.get_readonly_fields(request_as_admin, Patient())


def test_branches_bands_and_requests_change_only_through_their_services(request_as_admin):
    assert {"organization", "is_active"} <= set(_admin(Location).get_readonly_fields(request_as_admin, Location()))
    assert {"assigned_pregnancy", "status", "ngo_status"} <= set(
        _admin(Device).get_readonly_fields(request_as_admin, Device())
    )
    assert "status" in _admin(OrganizationDeactivationRequest).get_readonly_fields(request_as_admin)
    assert _admin(RiskAssessment).has_change_permission(request_as_admin) is False
    assert _admin(NgoInfoRequest).has_add_permission(request_as_admin) is False


def test_an_account_in_use_keeps_its_address_and_tenant(request_as_admin):
    in_use = User(email="x@example.test")
    in_use.set_password("Str0ng-Passw0rd!")
    fields = _admin(User).get_readonly_fields(request_as_admin, in_use)
    assert {"organization", "ngo", "email"} <= set(fields)
    invited = User(email="y@example.test")
    invited.set_unusable_password()
    assert "email" not in _admin(User).get_readonly_fields(request_as_admin, invited)
    assert _admin(Role).get_readonly_fields(request_as_admin, Role()) == ["code"]


def test_the_admin_change_pages_still_open(client, admin_user, make_hospital, make_staff):
    from django.conf import settings  # noqa: PLC0415

    hospital = make_hospital("Admin Pages Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@adminpages.test")
    from momcare_platform.core.locations.services import ensure_default_location  # noqa: PLC0415

    location = ensure_default_location(hospital.org)
    client.force_login(admin_user)
    for url in (
        f"/admin/users/user/{nurse.pk}/change/",
        f"/admin/staff/staff/{nurse.staff.pk}/change/",
        f"/admin/locations/location/{location.pk}/change/",
    ):
        assert client.get(url).status_code == 200, url
