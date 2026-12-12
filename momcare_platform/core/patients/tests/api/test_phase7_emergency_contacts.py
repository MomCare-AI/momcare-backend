"""Phase 7 (MC-003): several emergency contacts per woman, one primary.

* Staff CRUD under the patient; another hospital's patient (or another
  patient's contact) is 404.
* The last contact can never be removed; removing deactivates.
* The deprecated ``emergency_contact_*`` fields mirror the primary contact,
  and a legacy write edits it.
* At least one contact at onboarding while ``MOMCARE_STRICT_ONBOARDING`` is on;
  the live (lenient) portal is not refused.
* Her own ``my-emergency-contacts``: kept on her account before enrolment,
  moved onto her record when a hospital enrols her.
"""

from __future__ import annotations

import json

import pytest

from momcare_platform.conftest import with_onboarding_defaults
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.patients.models import EmergencyContact, Patient, PatientProfile
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.patients.tests.conftest import patch_json, post_json

pytestmark = pytest.mark.django_db

PATIENTS = "/api/patients/"
MINE = "/api/my-emergency-contacts/"
BILAL = {"name": "Bilal Ahmed", "relation": "Husband", "phone": "03007654321", "email": "bilal@family.test"}
AMNA = {"name": "Amna Bibi", "relation": "Sister", "phone": "03007654399"}


def contacts_url(patient, contact=None):
    base = f"{PATIENTS}{patient.id}/emergency-contacts/"
    return f"{base}{contact}/" if contact else base


def walk_in(hospital, **extra):
    return onboard_patient(
        organization=hospital.org,
        patient_data={"first_name": "Ayesha", "last_name": "Bibi"},
        **extra,
    )


@pytest.fixture
def hospitals(make_hospital):
    return make_hospital("Contacts Hospital"), make_hospital("Other Contacts Hospital")


# ── Staff (web) ──────────────────────────────────────────────────────────────


def test_staff_add_list_and_promote_contacts(client, auth, hospitals):
    hospital, _ = hospitals
    patient = walk_in(hospital)
    headers = auth(hospital.admin.email)

    first = post_json(client, contacts_url(patient), BILAL, headers)
    second = post_json(client, contacts_url(patient), AMNA, headers)
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["is_primary"] is True  # the first is always primary
    assert second.json()["is_primary"] is False

    promoted = patch_json(client, contacts_url(patient, second.json()["id"]), {"is_primary": True}, headers)
    assert promoted.status_code == 200 and promoted.json()["is_primary"] is True

    body = client.get(contacts_url(patient), **headers).json()
    assert [(c["name"], c["is_primary"]) for c in body["results"]] == [("Amna Bibi", True), ("Bilal Ahmed", False)]
    patient.refresh_from_db()
    # The deprecated single-contact fields mirror the primary one.
    assert (patient.emergency_contact_name, patient.emergency_contact_phone) == ("Amna Bibi", "03007654399")
    detail = client.get(f"{PATIENTS}{patient.id}/", **headers).json()
    assert [c["name"] for c in detail["emergency_contacts"]] == ["Amna Bibi", "Bilal Ahmed"]


def test_contact_fields_are_validated(client, auth, hospitals):
    hospital, _ = hospitals
    patient = walk_in(hospital)
    headers = auth(hospital.admin.email)

    response = post_json(client, contacts_url(patient), {"name": "...", "relation": "", "phone": "abc"}, headers)

    assert response.status_code == 400
    assert {"name", "relation", "phone"} <= set(response.json())


def test_the_last_contact_cannot_be_removed(client, auth, hospitals):
    hospital, _ = hospitals
    patient = walk_in(hospital)
    headers = auth(hospital.admin.email)
    only = post_json(client, contacts_url(patient), BILAL, headers).json()

    refused = client.delete(contacts_url(patient, only["id"]), **headers)
    assert refused.status_code == 400
    assert "At least one emergency contact" in refused.json()["detail"]

    other = post_json(client, contacts_url(patient), AMNA, headers).json()
    assert client.delete(contacts_url(patient, only["id"]), **headers).status_code == 204
    # Deactivated, never deleted; the other became primary.
    removed = EmergencyContact.objects.get(pk=only["id"])
    assert removed.is_active is False
    assert EmergencyContact.objects.get(pk=other["id"]).is_primary is True
    assert client.get(contacts_url(patient, only["id"]), **headers).status_code == 404


def test_a_legacy_write_edits_the_primary_contact(client, auth, hospitals):
    hospital, _ = hospitals
    patient = walk_in(hospital)
    headers = auth(hospital.admin.email)
    post_json(client, contacts_url(patient), BILAL, headers)

    response = patch_json(client, f"{PATIENTS}{patient.id}/", {"emergency_contact_phone": "03001110000"}, headers)

    assert response.status_code == 200
    [primary] = response.json()["emergency_contacts"]
    assert primary["phone"] == "03001110000"
    assert response.json()["emergency_contact_phone"] == "03001110000"


def test_another_hospitals_patient_and_another_patients_contact_are_404(client, auth, hospitals):
    hospital, other = hospitals
    ours = walk_in(hospital)
    theirs = walk_in(other)
    sibling = walk_in(hospital)
    headers = auth(hospital.admin.email)
    their_contact = post_json(client, contacts_url(theirs), BILAL, auth(other.admin.email)).json()
    sibling_contact = post_json(client, contacts_url(sibling), BILAL, headers).json()

    assert client.get(contacts_url(theirs), **headers).status_code == 404
    assert post_json(client, contacts_url(theirs), AMNA, headers).status_code == 404
    assert client.get(contacts_url(theirs, their_contact["id"]), **headers).status_code == 404
    # A real contact id, but of another patient: not reachable through this one.
    for contact_id in (their_contact["id"], sibling_contact["id"]):
        assert patch_json(client, contacts_url(ours, contact_id), {"name": "Changed"}, headers).status_code == 404
        assert client.delete(contacts_url(ours, contact_id), **headers).status_code == 404
    assert EmergencyContact.objects.get(pk=sibling_contact["id"]).name == "Bilal Ahmed"


def test_at_most_five_contacts(client, auth, hospitals, settings):
    hospital, _ = hospitals
    patient = walk_in(hospital)
    headers = auth(hospital.admin.email)
    for index in range(settings.MOMCARE_MAX_EMERGENCY_CONTACTS):
        body = {**AMNA, "phone": f"030076543{index:02d}"}
        assert post_json(client, contacts_url(patient), body, headers).status_code == 201
    assert post_json(client, contacts_url(patient), BILAL, headers).status_code == 400


# ── Onboarding ───────────────────────────────────────────────────────────────


ONBOARD = {
    "first_name": "Ayesha",
    "last_name": "Bibi",
    "date_of_birth": "1996-04-12",
    "address_line1": "House 12, Street 4",
    "address_line2": "F-7",
    "city": "Islamabad",
    "state": "ICT",
    "postal_code": "44000",
    "country": "Pakistan",
}


def test_strict_onboarding_needs_a_contact(client, auth, hospitals, settings):
    settings.MOMCARE_STRICT_ONBOARDING = True
    hospital, _ = hospitals
    headers = auth(hospital.admin.email)

    refused = post_json(client, PATIENTS, ONBOARD, headers)
    assert refused.status_code == 400 and "emergency_contacts" in refused.json()

    listed = post_json(client, PATIENTS, {**ONBOARD, "emergency_contacts": [BILAL, AMNA]}, headers)
    assert listed.status_code == 201, listed.content
    assert [c["name"] for c in listed.json()["emergency_contacts"]] == ["Bilal Ahmed", "Amna Bibi"]

    legacy = post_json(
        client,
        PATIENTS,
        {
            **ONBOARD,
            "first_name": "Sana",
            "emergency_contact_name": "Omar Khan",
            "emergency_contact_phone": "03001234567",
            "emergency_contact_relation": "Brother",
        },
        headers,
    )
    assert legacy.status_code == 201, legacy.content
    assert [c["name"] for c in legacy.json()["emergency_contacts"]] == ["Omar Khan"]


def test_the_live_portal_is_not_refused_while_lenient(client, auth, hospitals, settings):
    """Production runs with MOMCARE_STRICT_ONBOARDING off until the portal sends
    the new fields; it must keep working without a contact."""
    settings.MOMCARE_STRICT_ONBOARDING = False
    hospital, _ = hospitals
    response = post_json(client, PATIENTS, ONBOARD, auth(hospital.admin.email))
    assert response.status_code == 201, response.content
    assert response.json()["emergency_contacts"] == []


def test_two_primaries_in_one_form_are_refused(client, auth, hospitals):
    hospital, _ = hospitals
    body = with_onboarding_defaults(
        {**ONBOARD, "emergency_contacts": [{**BILAL, "is_primary": True}, {**AMNA, "is_primary": True}]}
    )
    response = post_json(client, PATIENTS, body, auth(hospital.admin.email))
    assert response.status_code == 400 and "emergency_contacts" in response.json()


# ── Hers (mobile) ────────────────────────────────────────────────────────────


def test_she_keeps_contacts_before_enrolment(client, registered_patient):
    user, headers = registered_patient("early-contacts@example.test")

    created = post_json(client, MINE, BILAL, headers)
    assert created.status_code == 201
    post_json(client, MINE, AMNA, headers)

    body = client.get(MINE, **headers).json()
    assert body["count"] == 2
    with bypass_rls():
        rows = list(EmergencyContact.objects.filter(user=user))
    assert {row.organization_id for row in rows} == {None}  # no hospital sees them
    # Her profile's single-contact fields mirror the primary one.
    assert PatientProfile.objects.get(user=user).emergency_contact_name == "Bilal Ahmed"


def test_another_womans_contact_is_404(client, registered_patient):
    _, hers = registered_patient("hers@example.test")
    _, others = registered_patient("others@example.test")
    theirs = post_json(client, MINE, BILAL, others).json()

    assert client.get(f"{MINE}{theirs['id']}/", **hers).status_code == 404
    assert patch_json(client, f"{MINE}{theirs['id']}/", {"name": "Changed"}, hers).status_code == 404
    assert client.delete(f"{MINE}{theirs['id']}/", **hers).status_code == 404


def test_staff_cannot_use_her_endpoint(client, auth, hospitals):
    hospital, _ = hospitals
    assert client.get(MINE, **auth(hospital.admin.email)).status_code == 403


def test_enrolment_moves_her_contacts_onto_her_record(client, auth, hospitals, registered_patient, complete_profile):
    hospital, _ = hospitals
    user, headers = registered_patient("moving@example.test")
    complete_profile(headers)  # her profile's contact: Bilal Ahmed (the mirror)
    post_json(client, MINE, AMNA, headers)
    request_id = post_json(client, "/api/my-requests/", {"organization": str(hospital.org.id)}, headers).json()["id"]
    staff = auth(hospital.admin.email)

    detail = client.get(f"/api/patient-requests/{request_id}/", **staff).json()
    form = with_onboarding_defaults({**detail["profile"], "join_request": request_id})
    saved = post_json(client, PATIENTS, form, staff)
    assert saved.status_code == 201, saved.content

    patient = Patient.objects.get(pk=saved.json()["id"])
    names = [(c["name"], c["is_primary"]) for c in client.get(contacts_url(patient), **staff).json()["results"]]
    # Her own two, once each (the form's copy of Bilal was a duplicate), hers still primary.
    assert names == [("Bilal Ahmed", True), ("Amna Bibi", False)]
    with bypass_rls():
        assert not EmergencyContact.objects.filter(user=user).exists()
    # And her app now edits the same rows.
    assert [c["name"] for c in client.get(MINE, **headers).json()["results"]] == ["Bilal Ahmed", "Amna Bibi"]
    assert json.dumps(client.get(MINE, **headers).json()).count("Bilal") == 1


def test_a_blank_legacy_phone_never_empties_the_primary_contact(client, auth, hospitals):
    """DRF returned "" before the phone rule ran, and the primary contact was
    left with no number (MC-003: always somebody to call; 12 Dec 2026)."""
    hospital, _ = hospitals
    patient = walk_in(hospital)
    headers = auth(hospital.admin.email)
    post_json(client, contacts_url(patient), BILAL, headers)

    response = patch_json(
        client, f"{PATIENTS}{patient.id}/", {"emergency_contact_phone": "", "emergency_contact_relation": ""}, headers
    )

    assert response.status_code == 200, response.content
    [primary] = response.json()["emergency_contacts"]
    assert primary["phone"] == BILAL["phone"] and primary["relation"] == BILAL["relation"]
