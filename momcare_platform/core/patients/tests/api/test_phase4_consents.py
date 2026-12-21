"""Phase 4 (D22): per-purpose consent.

* One current answer per purpose, with an append-only history of changes.
* She can consent in the app before any hospital has enrolled her; once a
  hospital onboards her, that hospital sees those consents.
* Staff record consent at onboarding; another hospital's patient is 404.
* ``has_consent`` is "no" for never-asked and for withdrawn.
"""

from __future__ import annotations

import json

import pytest
from django.conf import settings

from momcare_platform.conftest import with_onboarding_defaults
from momcare_platform.core.patients.consents import has_consent, record_consent
from momcare_platform.core.patients.models import (
    Patient,
    PatientConsent,
    PatientConsentEvent,
)
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.patients.tests.conftest import post_json
from momcare_platform.core.users.models import Role, User

pytestmark = pytest.mark.django_db

MY_CONSENTS = "/api/my-consents/"


def put_json(client, url, body, headers):
    return client.put(url, data=json.dumps(body), content_type="application/json", **headers)


def walk_in(hospital, first_name="Ayesha"):
    return onboard_patient(organization=hospital.org, patient_data={"first_name": first_name, "last_name": "Bibi"})


def by_purpose(body):
    return {row["purpose"]: row for row in body["results"]}


# ── Her own consents (mobile) ────────────────────────────────────────────────


def test_before_any_answer_every_purpose_is_not_recorded(client, registered_patient):
    _, headers = registered_patient()

    body = client.get(MY_CONSENTS, **headers).json()

    assert body["count"] == 7
    assert {row["status"] for row in body["results"]} == {"not_recorded"}
    assert set(by_purpose(body)) == {
        "family_alerts",
        "ngo_band_programme",
        "emergency_location",
        "document_storage",
        "ai_meal_recognition",
        # Phase 19 (design X5).
        "family_access",
        # Her AI assistant (21 Dec 2026).
        "ai_assistant",
    }


def test_she_can_consent_before_enrolment(client, registered_patient):
    """D18: the NGO band programme is open to her before any hospital."""
    user, headers = registered_patient()

    response = put_json(client, f"{MY_CONSENTS}ngo_band_programme/", {"status": "granted"}, headers)

    assert response.status_code == 200, response.content
    assert response.json()["granted"] is True
    assert response.json()["text_version"] == "2026-12-01"
    row = PatientConsent.objects.get()
    assert (row.user, row.patient, row.organization) == (user, None, None)
    assert has_consent(user, "ngo_band_programme") is True
    assert has_consent(user, "family_alerts") is False


def test_withdrawing_keeps_the_history(client, registered_patient):
    user, headers = registered_patient()
    url = f"{MY_CONSENTS}family_alerts/"
    put_json(client, url, {"status": "granted"}, headers)
    put_json(client, url, {"status": "withdrawn"}, headers)

    assert has_consent(user, "family_alerts") is False
    events = list(PatientConsentEvent.objects.order_by("created_at").values_list("previous_status", "status"))
    assert events == [("", "granted"), ("granted", "withdrawn")]
    assert PatientConsent.objects.count() == 1, "one current row per purpose"


def test_the_same_answer_twice_adds_no_history(client, registered_patient):
    _, headers = registered_patient()
    url = f"{MY_CONSENTS}document_storage/"
    put_json(client, url, {"status": "granted"}, headers)
    again = put_json(client, url, {"status": "granted"}, headers)

    assert again.json()["changed"] is False
    assert PatientConsentEvent.objects.count() == 1


def test_unknown_purpose_status_and_text_version_are_refused(client, registered_patient):
    _, headers = registered_patient()

    assert put_json(client, f"{MY_CONSENTS}marketing/", {"status": "granted"}, headers).status_code == 404
    assert put_json(client, f"{MY_CONSENTS}sos/", {"status": "granted"}, headers).status_code == 404
    assert put_json(client, f"{MY_CONSENTS}family_alerts/", {"status": "maybe"}, headers).status_code == 400
    response = put_json(client, f"{MY_CONSENTS}family_alerts/", {"status": "granted", "text_version": "v0"}, headers)
    assert response.status_code == 400
    assert PatientConsent.objects.count() == 0


def test_staff_cannot_use_the_patient_endpoint(client, make_hospital, auth):
    hospital = make_hospital("Staff Not Patient Hospital")
    response = put_json(client, f"{MY_CONSENTS}family_alerts/", {"status": "granted"}, auth(hospital.admin.email))
    assert response.status_code == 403


def test_she_sees_only_her_own_consents(client, registered_patient):
    first, first_headers = registered_patient("one@consent.test")
    _, second_headers = registered_patient("two@consent.test")
    put_json(client, f"{MY_CONSENTS}family_alerts/", {"status": "granted"}, first_headers)

    theirs = by_purpose(client.get(MY_CONSENTS, **second_headers).json())

    assert theirs["family_alerts"]["status"] == "not_recorded"


# ── Onboarding links her earlier consents to the hospital ────────────────────


def test_onboarding_makes_her_earlier_consent_visible_to_that_hospital(
    client, make_hospital, registered_patient, complete_profile, auth
):
    hospital = make_hospital("Consent Onboarding Hospital")
    user, headers = registered_patient()
    complete_profile(headers)
    put_json(client, f"{MY_CONSENTS}ngo_band_programme/", {"status": "granted"}, headers)
    request_id = post_json(client, "/api/my-requests/", {"organization": str(hospital.org.id)}, headers).json()["id"]
    staff = auth(hospital.admin.email)
    detail = client.get(f"/api/patient-requests/{request_id}/", **staff).json()
    onboarded = post_json(
        client, "/api/patients/", with_onboarding_defaults({**detail["profile"], "join_request": request_id}), staff
    )
    assert onboarded.status_code == 201, onboarded.content
    patient = Patient.objects.get(user=user)

    row = PatientConsent.objects.get()
    assert (row.patient, row.organization) == (patient, hospital.org)
    assert set(PatientConsentEvent.objects.values_list("organization", flat=True)) == {hospital.org.id}
    seen = by_purpose(client.get(f"/api/patients/{patient.id}/consents/", **staff).json())
    assert seen["ngo_band_programme"]["status"] == "granted"
    assert has_consent(patient, "ngo_band_programme") is True


# ── Staff record consent (web) ───────────────────────────────────────────────


def test_staff_record_consent_at_onboarding(client, make_hospital, auth):
    hospital = make_hospital("Record Consent Hospital")
    patient = walk_in(hospital)
    staff = auth(hospital.admin.email)

    response = post_json(
        client,
        f"/api/patients/{patient.id}/consents/",
        {"purpose": "family_alerts", "status": "granted", "note": "Signed the paper form at booking."},
        staff,
    )

    assert response.status_code == 201, response.content
    body = response.json()
    assert body["recorded_via"] == "staff"
    assert body["recorded_by"]["id"] == str(hospital.admin.id)
    row = PatientConsent.objects.get()
    assert (row.patient, row.organization, row.user) == (patient, hospital.org, None)
    history = client.get(f"/api/patients/{patient.id}/consents/history/", **staff).json()
    assert history["count"] == 1
    assert history["results"][0]["note"] == "Signed the paper form at booking."
    assert has_consent(patient, "family_alerts") is True


def test_a_staff_record_also_reaches_her_app(client, make_hospital, auth, make_staff):
    """Recorded at the desk, seen in her app: one consent, two doors."""
    hospital = make_hospital("Both Doors Hospital")
    patient = walk_in(hospital)
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@bothdoors.test")

    user = User.objects.create_user(
        email="mother@bothdoors.test",
        password="MotherPass!2026",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        organization=hospital.org,
        is_email_verified=True,
    )
    patient.user = user
    patient.save(update_fields=["user", "updated_at"])
    post_json(
        client,
        f"/api/patients/{patient.id}/consents/",
        {"purpose": "emergency_location", "status": "granted"},
        auth(nurse.email),
    )

    mine = by_purpose(client.get(MY_CONSENTS, **auth(user.email, "MotherPass!2026")).json())

    assert mine["emergency_location"]["status"] == "granted"
    assert has_consent(user, "emergency_location") is True


def test_another_hospitals_patient_is_404(client, make_hospital, auth):
    """Fault-injected: with PatientConsentListView looking the patient up
    unscoped (``Patient.objects.get``) the GET answers 200 and the POST writes."""
    ours = make_hospital("Consent Owner Hospital")
    theirs = make_hospital("Consent Rival Hospital")
    patient = walk_in(ours)
    rival = auth(theirs.admin.email)

    assert client.get(f"/api/patients/{patient.id}/consents/", **rival).status_code == 404
    assert client.get(f"/api/patients/{patient.id}/consents/history/", **rival).status_code == 404
    response = post_json(
        client, f"/api/patients/{patient.id}/consents/", {"purpose": "family_alerts", "status": "granted"}, rival
    )
    assert response.status_code == 404
    assert PatientConsent.objects.count() == 0


def test_a_patient_cannot_use_the_staff_endpoint(client, make_hospital, registered_patient):
    hospital = make_hospital("Patient Not Staff Hospital")
    patient = walk_in(hospital)
    _, headers = registered_patient()
    assert client.get(f"/api/patients/{patient.id}/consents/", **headers).status_code == 403


def test_staff_must_name_a_known_purpose(client, make_hospital, auth):
    hospital = make_hospital("Purpose Rules Hospital")
    patient = walk_in(hospital)
    response = post_json(
        client,
        f"/api/patients/{patient.id}/consents/",
        {"purpose": "marketing", "status": "granted"},
        auth(hospital.admin.email),
    )
    assert response.status_code == 400


# ── has_consent ──────────────────────────────────────────────────────────────


def test_has_consent_rules(make_hospital):
    hospital = make_hospital("Has Consent Hospital")
    patient = walk_in(hospital)

    assert has_consent(patient, "document_storage") is False, "never asked is no"
    record_consent(
        purpose="document_storage", status="granted", patient=patient, recorded_by=hospital.admin, recorded_via="staff"
    )
    assert has_consent(patient, "document_storage") is True
    record_consent(
        purpose="document_storage",
        status="withdrawn",
        patient=patient,
        recorded_by=hospital.admin,
        recorded_via="staff",
    )
    assert has_consent(patient, "document_storage") is False, "withdrawn is no"
    assert has_consent(None, "document_storage") is False
    with pytest.raises(ValueError):
        has_consent(patient, "marketing")


def test_a_new_text_version_is_a_change(make_hospital, settings):
    settings.MOMCARE_CONSENT_TEXT_VERSIONS = {**settings.MOMCARE_CONSENT_TEXT_VERSIONS, "family_alerts": ["v1", "v2"]}
    hospital = make_hospital("Text Version Hospital")
    patient = walk_in(hospital)
    common = {"purpose": "family_alerts", "status": "granted", "patient": patient, "recorded_by": hospital.admin}

    record_consent(**common, recorded_via="staff", text_version="v1")
    _, changed = record_consent(**common, recorded_via="staff", text_version="v2")

    assert changed is True
    assert list(PatientConsentEvent.objects.order_by("created_at").values_list("text_version", flat=True)) == [
        "v1",
        "v2",
    ]
