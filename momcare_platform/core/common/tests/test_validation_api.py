"""The shared rules are actually enforced at the API, on every write endpoint
the roadmap lists — not only defined. One representative bad value per
serializer; the rule-by-rule edges are in test_validators.py.

Also the 500s Phase 1 fixed: a duplicate phone at patient self-registration,
an employee-id clash with another hospital, and an IntegrityError that slips
past every serializer check.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.conf import settings
from django.db import IntegrityError
from django.utils import timezone

from momcare_platform.conftest import with_onboarding_defaults
from momcare_platform.core.common.exceptions import CONFLICT_DETAIL
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.staff.models import Staff
from momcare_platform.core.staff.services import _next_employee_id

pytestmark = pytest.mark.django_db


PATIENTS = "/api/patients/"
ADDRESS = {
    "address_line1": "House 12, Street 4",
    "address_line2": "F-7",
    "city": "Islamabad",
    "state": "ICT",
    "postal_code": "44000",
    "country": "Pakistan",
}


def post(client, url, body, headers=None):
    return client.post(
        url,
        data=json.dumps(with_onboarding_defaults(body) if url == PATIENTS else body),
        content_type="application/json",
        **(headers or {}),
    )


def patch(client, url, body, headers=None):
    return client.patch(url, data=json.dumps(body), content_type="application/json", **(headers or {}))


# ── The headline case ────────────────────────────────────────────────────────


def test_a_patient_named_123_is_refused(client, make_hospital, auth):
    """The evaluation-rehearsal bug: first_name "123" was saved."""
    hospital = make_hospital("Numbers Hospital")
    response = post(client, PATIENTS, {"first_name": "123", **ADDRESS}, auth(hospital.admin.email))

    assert response.status_code == 400
    assert "first_name" in response.json()
    assert not Patient.objects.exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("last_name", "B1bi"),
        ("phone", "1111111"),
        ("national_id", "12"),
        ("emergency_contact_name", "..."),
        ("emergency_contact_email", "x@gmail"),
        ("city", "Islamabad 2"),
        ("postal_code", "4"),
        ("address_line1", "##"),
        ("date_of_birth", (timezone.localdate() + timedelta(days=1)).isoformat()),
        ("country", "Narnia"),
    ],
)
def test_patient_onboarding_applies_each_rule(client, make_hospital, auth, field, value):
    hospital = make_hospital("Rules Hospital")
    response = post(client, PATIENTS, {"first_name": "Ayesha", **ADDRESS, field: value}, auth(hospital.admin.email))

    assert response.status_code == 400, response.content
    assert field in response.json()


def test_patient_patch_applies_the_rules_and_blank_national_id_becomes_null(client, make_hospital, auth):
    hospital = make_hospital("Patch Hospital")
    headers = auth(hospital.admin.email)
    patient_id = post(
        client, PATIENTS, {"first_name": "Ayesha", "national_id": "61101-1234567-8", **ADDRESS}, headers
    ).json()["id"]

    refused = patch(client, f"{PATIENTS}{patient_id}/", {"first_name": "123"}, headers)
    cleared = patch(client, f"{PATIENTS}{patient_id}/", {"national_id": ""}, headers)

    assert refused.status_code == 400
    assert "first_name" in refused.json()
    assert cleared.status_code == 200, cleared.content
    assert Patient.objects.get(id=patient_id).national_id is None


def test_pregnancy_rules_lmp_and_gravida_para(client, make_hospital, auth):
    hospital = make_hospital("Pregnancy Rules Hospital")
    headers = auth(hospital.admin.email)
    old_lmp = (timezone.localdate() - timedelta(weeks=45)).isoformat()
    good_lmp = (timezone.localdate() - timedelta(weeks=20)).isoformat()

    too_old = post(client, PATIENTS, {"first_name": "Ayesha", **ADDRESS, "pregnancy": {"lmp": old_lmp}}, headers)
    para_over = post(
        client,
        PATIENTS,
        {"first_name": "Ayesha", **ADDRESS, "pregnancy": {"lmp": good_lmp, "gravida": 1, "para": 2}},
        headers,
    )

    assert too_old.status_code == 400
    assert "lmp" in json.dumps(too_old.json())
    assert para_over.status_code == 400
    assert "para" in json.dumps(para_over.json())


def test_staff_invite_applies_the_rules(client, make_hospital, auth):
    hospital = make_hospital("Staff Rules Hospital")
    headers = auth(hospital.admin.email)

    response = post(
        client,
        "/api/staff/",
        {"email": "Nurse.One@Example.com", "first_name": "N0rse", "role_code": settings.ROLE_HOSPITAL_ADMIN},
        headers,
    )
    assert response.status_code == 400
    assert "first_name" in response.json()

    created = post(
        client,
        "/api/staff/",
        {"email": "Nurse.One@Example.com", "first_name": "Nadia", "role_code": settings.ROLE_HOSPITAL_ADMIN},
        headers,
    )
    assert created.status_code == 201, created.content
    assert created.json()["email"] == "nurse.one@example.com", "P4: stored lowercase"


def test_secondary_provider_location_tag_and_device_rules(client, make_hospital, auth):
    hospital = make_hospital("Catalogue Rules Hospital")
    headers = auth(hospital.admin.email)

    provider = post(client, "/api/secondary-providers/", {"name": "Dr 007"}, headers)
    location = post(client, "/api/locations/", {"name": "!!!", "location_manager": str(hospital.admin.id)}, headers)
    tag = post(client, "/api/clinical-tags/", {"name": "---", "organization": str(hospital.org.id)}, headers)
    device = post(client, "/api/devices/", {"serial_number": "#1"}, headers)

    assert provider.status_code == 400 and "name" in provider.json()
    assert location.status_code == 400 and "name" in location.json()
    assert tag.status_code == 400 and "name" in tag.json()
    assert device.status_code == 400 and "serial_number" in device.json()


def test_organisation_profile_rules(client, make_hospital, auth):
    hospital = make_hospital("Org Rules Hospital")
    response = patch(client, "/api/organization/me/", {"phone": "12"}, auth(hospital.admin.email))

    assert response.status_code == 400
    assert "phone" in response.json()


def test_hospital_registration_rules(client):
    response = post(
        client,
        "/api/organization/onboard/",
        {
            "first_name": "123",
            "last_name": "Khan",
            "email": "owner@newhospital.test",
            "password": "weakpassword",
            "org_name": "New Hospital",
            "license_number": "PMDC-1234",
            "org_email": "info@newhospital.test",
            "org_phone": "0511234567",
            **ADDRESS,
        },
    )
    assert response.status_code == 400
    body = response.json()
    assert "first_name" in body
    assert "password" in body, "8+ chars, an uppercase letter and a digit"


# ── The 500s ─────────────────────────────────────────────────────────────────


def test_duplicate_phone_at_patient_self_registration_is_a_400(client, make_hospital):
    hospital = make_hospital("Phone Clash Hospital")
    hospital.admin.phone = "03001112223"
    hospital.admin.save(update_fields=["phone"])

    response = post(
        client,
        "/api/auth/patient/register/",
        {
            "email": "her@example.test",
            "password": "HerOwnPick!2026",
            "first_name": "Ayesha",
            "last_name": "Bibi",
            "phone": "03001112223",
            **ADDRESS,
        },
    )
    assert response.status_code == 400, response.content
    assert "phone" in response.json()


def test_employee_ids_skip_numbers_taken_at_another_hospital(make_hospital, make_staff):
    """The probe for a free employee id used to run under RLS, could not see
    another hospital's ids, and the INSERT failed on the platform-wide unique
    constraint. Here another hospital already holds the next candidate."""
    first = make_hospital("Sameprefix One")
    second = make_hospital("Sameprefix Two")
    taken = make_staff(first.org, settings.ROLE_NURSE, "nurse@one.test")
    Staff.objects.filter(user=taken).update(employee_id="SAME-0001")

    candidate = _next_employee_id(second.org)

    assert candidate != "SAME-0001"


def test_an_integrity_error_that_slips_through_is_a_409_not_a_500(client, make_hospital, auth, monkeypatch):
    hospital = make_hospital("Race Hospital")
    headers = auth(hospital.admin.email)

    def collide(*args, **kwargs):
        raise IntegrityError('duplicate key value violates unique constraint "x"')

    monkeypatch.setattr("momcare_platform.core.patients.api.views.onboard_patient", collide)
    response = post(client, PATIENTS, {"first_name": "Ayesha", **ADDRESS}, headers)

    assert response.status_code == 409
    assert response.json()["detail"] == CONFLICT_DETAIL
    assert "duplicate key" not in response.content.decode(), "never echo the database's message"
