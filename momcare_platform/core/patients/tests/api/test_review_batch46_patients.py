"""Review batch 46: patient records and episodes.

- A pregnancy could be CREATED already ended (status delivered, an outcome
  date), skipping end_episode().
- Reactivating a patient brought her care team back over its limit.
- A national ID differing only in letter case slipped past the constraint.
- Enrolment could leave her with more emergency contacts than the maximum.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from django.conf import settings

from momcare_platform.core.patients.emergency_contacts import link_user_contacts_to_patient
from momcare_platform.core.patients.models import EmergencyContact, Patient, Pregnancy
from momcare_platform.core.patients.services import create_pregnancy, onboard_patient
from momcare_platform.core.users.models import Role, User

pytestmark = pytest.mark.django_db
LMP = (date.today() - timedelta(weeks=20)).isoformat()


def _post(client, headers, url, body):
    return client.post(url, data=json.dumps(body), content_type="application/json", **headers)


def test_a_pregnancy_cannot_be_created_already_ended(client, make_hospital, auth):
    hospital = make_hospital("Ended Episode Hospital")
    patient = onboard_patient(organization=hospital.org, patient_data={"first_name": "Ayesha", "last_name": "Bibi"})
    url = f"/api/patients/{patient.pk}/pregnancies/"
    refused = _post(client, auth(hospital.admin.email), url, {"lmp": LMP, "status": "delivered", "outcome_date": LMP})
    assert refused.status_code == 400, refused.content
    assert not Pregnancy.objects.filter(patient=patient).exists()
    opened = _post(client, auth(hospital.admin.email), url, {"lmp": LMP, "outcome_date": LMP})
    assert opened.status_code == 201, opened.content
    assert Pregnancy.objects.get(patient=patient).outcome_date is None


def test_reactivating_her_does_not_put_her_nurse_over_their_limit(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Capacity Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "full-nurse@capacity.test")
    type(nurse.staff).objects.filter(pk=nurse.staff.pk).update(max_patients=1)
    first = onboard_patient(organization=hospital.org, patient_data={"first_name": "Ayesha", "last_name": "Bibi"})
    create_pregnancy(patient=first, data={"lmp": date.fromisoformat(LMP), "nurse": nurse.staff})
    headers = auth(hospital.admin.email)
    assert _post(client, headers, f"/api/patients/{first.pk}/deactivate/", {"reason": "Left"}).status_code == 200
    # Her slot was freed and given to someone else.
    second = onboard_patient(organization=hospital.org, patient_data={"first_name": "Hina", "last_name": "Bibi"})
    create_pregnancy(patient=second, data={"lmp": date.fromisoformat(LMP), "nurse": nurse.staff})

    response = _post(client, headers, f"/api/patients/{first.pk}/reactivate/", {})
    assert response.status_code == 409, response.content
    first.refresh_from_db()
    assert first.is_active is False


def test_a_national_id_is_stored_in_one_case(client, make_hospital, auth):
    hospital = make_hospital("Case Hospital")
    patient = onboard_patient(organization=hospital.org, patient_data={"first_name": "Ayesha", "last_name": "Bibi"})
    response = client.patch(
        f"/api/patients/{patient.pk}/",
        data=json.dumps({"national_id": " ab1234567 "}),
        content_type="application/json",
        **auth(hospital.admin.email),
    )
    assert response.status_code == 200, response.content
    assert Patient.objects.get(pk=patient.pk).national_id == "AB1234567"


def test_enrolment_never_leaves_her_with_more_contacts_than_the_maximum(make_hospital):
    hospital = make_hospital("Contacts Hospital")
    user = User.objects.create_user(
        email="her@contacts.test", password="x-Strong-Pass-1", role=Role.objects.get(code=settings.ROLE_PATIENT)
    )
    patient = onboard_patient(organization=hospital.org, patient_data={"first_name": "Ayesha", "last_name": "Bibi"})
    Patient.objects.filter(pk=patient.pk).update(user=user)
    patient.refresh_from_db()
    for n in range(3):  # the onboarding form's
        EmergencyContact.objects.create(
            organization=hospital.org,
            patient=patient,
            name=f"Form {n}",
            relation="Sister",
            phone=f"0300111000{n}",
            is_primary=n == 0,
        )
    for n in range(3):  # hers, kept in the app
        EmergencyContact.objects.create(
            user=user, name=f"Mine {n}", relation="Husband", phone=f"0300222000{n}", is_primary=n == 0
        )
    link_user_contacts_to_patient(patient)
    active = EmergencyContact.objects.filter(patient=patient, is_active=True)
    assert active.count() == settings.MOMCARE_MAX_EMERGENCY_CONTACTS
    assert active.filter(name__startswith="Mine").count() == 3  # hers win
