"""Phase 3 endpoints: data bounds, the safety-net reference, the new reading
and risk fields, the patient's risk reason, and the onboarding contract."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from django.conf import settings
from django.utils import timezone

from momcare_platform.conftest import FIRST_VISIT_LABS
from momcare_platform.core.locations.models import Location
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.modules.pregnancy.vitals.models import DataBound, DataBoundChange, RiskAssessment, VitalReading

pytestmark = pytest.mark.django_db

BOUNDS = "/api/data-bounds/"


def put(client, url, body, headers):
    return client.put(url, data=json.dumps(body), content_type="application/json", **headers)


def post(client, url, body, headers):
    return client.post(url, data=json.dumps(body), content_type="application/json", **headers)


@pytest.fixture
def patient_for(db):
    def _make(hospital, *, weeks=30):
        return onboard_patient(
            organization=hospital.org,
            patient_data={"first_name": "Ayesha", "last_name": "Bibi", "date_of_birth": date(1996, 4, 12)},
            pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=weeks)},
        )

    return _make


def effective(body, metric):
    return next(row for row in body["results"] if row["metric"] == metric)


SBP_150 = {
    "bounds": [{"metric": "systolic_bp", "normal_min": 95, "normal_max": 150}],
    "reason": "Chronic hypertension",
}


# ── Effective bounds and resolution order ───────────────────────────────────


def test_platform_bounds_are_the_default_everywhere(client, make_hospital, auth):
    hospital = make_hospital("Default Bounds")
    body = client.get(BOUNDS, **auth(hospital.admin.email)).json()

    sbp = effective(body, "systolic_bp")
    assert (sbp["normal_min"], sbp["normal_max"], sbp["source_level"], sbp["is_custom"]) == (
        100,
        139,
        "platform",
        False,
    )
    assert sbp["severe_high"] == 160
    assert {row["metric"] for row in body["results"]} >= {"spo2", "respiratory_rate", "glucose_fasting"}


def test_resolution_is_patient_then_location_then_organization(client, make_hospital, auth, patient_for):
    hospital = make_hospital("Resolution Hospital")
    admin = auth(hospital.admin.email)
    patient = patient_for(hospital)
    location = patient.location

    org_body = {"bounds": [{"metric": "heart_rate", "normal_min": 55, "normal_max": 105}], "reason": "Hospital policy"}
    assert put(client, f"{BOUNDS}organization/", org_body, admin).status_code == 200
    loc_body = {"bounds": [{"metric": "heart_rate", "normal_min": 50, "normal_max": 110}], "reason": "Ward policy"}
    assert put(client, f"{BOUNDS}locations/{location.id}/", loc_body, admin).status_code == 200

    hr = effective(client.get(f"{BOUNDS}?patient={patient.id}", **admin).json(), "heart_rate")
    assert (hr["normal_min"], hr["normal_max"], hr["source_level"], hr["is_custom"]) == (50, 110, "location", True)

    pat_body = {"bounds": [{"metric": "heart_rate", "normal_min": 45, "normal_max": 115}], "reason": "Athlete"}
    assert put(client, f"{BOUNDS}patients/{patient.id}/", pat_body, admin).status_code == 200
    hr = effective(client.get(f"{BOUNDS}?patient={patient.id}", **admin).json(), "heart_rate")
    assert (hr["normal_min"], hr["source_level"]) == (45, "patient")

    hr = effective(client.get(BOUNDS, **admin).json(), "heart_rate")
    assert (hr["normal_min"], hr["source_level"]) == (55, "organization")


def test_resetting_falls_back_to_the_inherited_bound(client, make_hospital, auth, patient_for):
    hospital = make_hospital("Reset Hospital")
    admin = auth(hospital.admin.email)
    patient = patient_for(hospital)
    put(client, f"{BOUNDS}patients/{patient.id}/", SBP_150, admin)

    reset = {
        "bounds": [{"metric": "systolic_bp", "normal_min": None, "normal_max": None}],
        "reason": "Back to default",
    }
    response = put(client, f"{BOUNDS}patients/{patient.id}/", reset, admin)

    assert response.status_code == 200
    sbp = effective(response.json(), "systolic_bp")
    assert (sbp["source_level"], sbp["normal_max"]) == ("platform", 139)
    assert DataBoundChange.objects.filter(patient=patient).count() == 2


def test_hemoglobin_platform_default_follows_her_trimester(client, make_hospital, auth, patient_for):
    hospital = make_hospital("Trimester Bounds")
    patient = patient_for(hospital, weeks=20)
    hb = effective(client.get(f"{BOUNDS}?patient={patient.id}", **auth(hospital.admin.email)).json(), "hemoglobin")
    assert hb["normal_min"] == 10.5


# ── Validation: inside the severe lines ─────────────────────────────────────


@pytest.mark.parametrize(
    "item",
    [
        {"metric": "systolic_bp", "normal_min": 85, "normal_max": 139},  # below the <90 severe line
        {"metric": "systolic_bp", "normal_min": 100, "normal_max": 160},  # at the >=160 severe line
        {"metric": "diastolic_bp", "normal_min": 50, "normal_max": 89},  # no severe line below 57: no loosening
        {"metric": "diastolic_bp", "normal_min": None, "normal_max": 89},  # low side checked: min required
        {"metric": "hemoglobin", "normal_min": 10, "normal_max": 17},  # no severe line above 16.0: no loosening
        {"metric": "hemoglobin", "normal_min": 10, "normal_max": None},  # high side checked: max required
        {"metric": "spo2", "normal_min": 92, "normal_max": None},
        {"metric": "systolic_bp", "normal_min": 130, "normal_max": 120},
        {"metric": "systolic_bp", "normal_min": 100, "normal_max": None},  # both sides required
    ],
)
def test_a_range_outside_the_severe_lines_is_refused(client, make_hospital, auth, item):
    hospital = make_hospital("Refuse Hospital")
    response = put(client, f"{BOUNDS}organization/", {"bounds": [item], "reason": "Test"}, auth(hospital.admin.email))

    assert response.status_code == 400
    assert item["metric"] in response.json()["bounds"]
    assert not DataBound.objects.exists()
    assert not DataBoundChange.objects.exists()


def test_one_bad_item_refuses_the_whole_request(client, make_hospital, auth):
    hospital = make_hospital("All Or Nothing")
    body = {
        "bounds": [
            {"metric": "heart_rate", "normal_min": 50, "normal_max": 110},
            {"metric": "spo2", "normal_min": 90, "normal_max": None},
        ],
        "reason": "Mixed",
    }
    assert put(client, f"{BOUNDS}organization/", body, auth(hospital.admin.email)).status_code == 400
    assert not DataBound.objects.exists()


def test_a_reason_is_required(client, make_hospital, auth):
    hospital = make_hospital("Reason Hospital")
    body = {"bounds": SBP_150["bounds"]}
    response = put(client, f"{BOUNDS}organization/", body, auth(hospital.admin.email))
    assert response.status_code == 400
    assert "reason" in response.json()


# ── Who may edit ────────────────────────────────────────────────────────────


def test_only_a_hospital_admin_edits_organization_bounds(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Org Edit Hospital")
    doctor = make_staff(hospital.org, settings.ROLE_PROVIDER, "doc@orgedit.test")
    assert put(client, f"{BOUNDS}organization/", SBP_150, auth(doctor.email)).status_code == 403
    assert put(client, f"{BOUNDS}organization/", SBP_150, auth(hospital.admin.email)).status_code == 200


def test_a_location_manager_edits_only_their_location(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Loc Edit Hospital")
    manager = make_staff(hospital.org, settings.ROLE_NURSE, "manager@locedit.test")
    other_nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@locedit.test")
    managed = Location.objects.create(organization=hospital.org, name="East Wing", location_manager=manager)
    other = Location.objects.create(organization=hospital.org, name="West Wing")

    assert put(client, f"{BOUNDS}locations/{managed.id}/", SBP_150, auth(manager.email)).status_code == 200
    assert put(client, f"{BOUNDS}locations/{other.id}/", SBP_150, auth(manager.email)).status_code == 403
    assert put(client, f"{BOUNDS}locations/{managed.id}/", SBP_150, auth(other_nurse.email)).status_code == 403
    assert put(client, f"{BOUNDS}locations/{other.id}/", SBP_150, auth(hospital.admin.email)).status_code == 200


def test_any_clinician_or_admin_edits_patient_bounds(client, make_hospital, make_staff, auth, patient_for):
    hospital = make_hospital("Patient Edit Hospital")
    patient = patient_for(hospital)
    url = f"{BOUNDS}patients/{patient.id}/"
    for role in (settings.ROLE_PROVIDER, settings.ROLE_NURSE, settings.ROLE_CARE_MANAGER):
        member = make_staff(hospital.org, role, f"{role}@patientedit.test")
        assert put(client, url, SBP_150, auth(member.email)).status_code == 200, role
    assert put(client, url, SBP_150, auth(hospital.admin.email)).status_code == 200


def test_a_patient_cannot_read_or_edit_bounds(client, make_hospital, auth, patient_for):
    """Bounds are hospital configuration, not her data."""
    from momcare_platform.core.users.models import Role, User  # noqa: PLC0415

    hospital = make_hospital("No Patient Bounds")
    patient = patient_for(hospital)
    user = User.objects.create_user(
        email="ayesha@nobounds.test",
        password="Patient!2026pass",
        organization=hospital.org,
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
    )
    patient.user = user
    patient.save(update_fields=["user"])
    headers = auth(user.email, "Patient!2026pass")

    assert client.get(BOUNDS, **headers).status_code == 403
    assert put(client, f"{BOUNDS}patients/{patient.id}/", SBP_150, headers).status_code == 403


# ── Tenancy: another hospital is 404, never 403 ─────────────────────────────


def test_another_hospitals_location_and_patient_are_404(client, make_hospital, auth, patient_for):
    ours = make_hospital("Our Hospital")
    theirs = make_hospital("Their Hospital")
    their_patient = patient_for(theirs)
    admin = auth(ours.admin.email)

    assert put(client, f"{BOUNDS}patients/{their_patient.id}/", SBP_150, admin).status_code == 404
    assert put(client, f"{BOUNDS}locations/{their_patient.location_id}/", SBP_150, admin).status_code == 404
    assert client.get(f"{BOUNDS}?patient={their_patient.id}", **admin).status_code == 404
    assert client.get(f"{BOUNDS}?location={their_patient.location_id}", **admin).status_code == 404
    assert client.get(f"{BOUNDS}history/?patient={their_patient.id}", **admin).status_code == 404


def test_another_hospitals_bounds_and_history_are_invisible(client, make_hospital, auth, patient_for):
    ours = make_hospital("Our Org Bounds")
    theirs = make_hospital("Their Org Bounds")
    put(client, f"{BOUNDS}organization/", SBP_150, auth(theirs.admin.email))

    body = client.get(BOUNDS, **auth(ours.admin.email)).json()
    assert effective(body, "systolic_bp")["source_level"] == "platform"
    assert client.get(f"{BOUNDS}history/", **auth(ours.admin.email)).json()["count"] == 0


# ── History ─────────────────────────────────────────────────────────────────


def test_history_records_who_when_old_new_and_why(client, make_hospital, auth, patient_for):
    hospital = make_hospital("History Bounds")
    admin = auth(hospital.admin.email)
    patient = patient_for(hospital)
    put(client, f"{BOUNDS}patients/{patient.id}/", SBP_150, admin)
    second = {"bounds": [{"metric": "systolic_bp", "normal_min": 95, "normal_max": 145}], "reason": "Tightened"}
    put(client, f"{BOUNDS}patients/{patient.id}/", second, admin)
    # Saving the same values again is not a change.
    put(client, f"{BOUNDS}patients/{patient.id}/", second, admin)

    body = client.get(f"{BOUNDS}history/?patient={patient.id}", **admin).json()

    assert body["count"] == 2
    newest = body["results"][0]
    assert (newest["old_max"], newest["new_max"], newest["reason"], newest["level"]) == (
        "150.00",
        "145.00",
        "Tightened",
        "patient",
    )
    assert newest["changed_by_name"] == hospital.admin.get_full_name()
    assert newest["changed_at"]


def test_history_rows_are_never_updated_by_later_changes(client, make_hospital, auth):
    hospital = make_hospital("Append Only")
    admin = auth(hospital.admin.email)
    put(client, f"{BOUNDS}organization/", SBP_150, admin)
    first = DataBoundChange.objects.get()
    put(
        client,
        f"{BOUNDS}organization/",
        {"bounds": [{"metric": "systolic_bp", "normal_min": 100, "normal_max": 145}], "reason": "Again"},
        admin,
    )
    first.refresh_from_db()
    assert (first.new_max, first.reason) == (150, "Chronic hypertension")


# ── A bound changes how her readings are scored ─────────────────────────────


def test_a_patient_bound_changes_the_next_readings_level(client, make_hospital, auth, patient_for):
    hospital = make_hospital("Scoring Bounds")
    patient = patient_for(hospital)
    pregnancy = patient.current_pregnancy
    put(client, f"{BOUNDS}patients/{patient.id}/", SBP_150, auth(hospital.admin.email))

    reading = VitalReading.objects.create(
        pregnancy=pregnancy,
        systolic_bp=145,
        diastolic_bp=80,
        source=VitalReading.SOURCE_MANUAL,
        recorded_at=timezone.now(),
    )
    assessment = reading.risk_assessments.get()
    assert assessment.safety_net_metrics["systolic_bp"]["level"] == "low"
    assert assessment.safety_net_metrics["systolic_bp"]["bound_source"] == "patient"


# ── Safety-net reference ────────────────────────────────────────────────────


def test_the_reference_table_is_public_and_cites_sources(client):
    body = client.get("/api/meta/safety-thresholds/").json()

    assert {row["metric"] for row in body["metrics"]} >= {"systolic_bp", "hemoglobin", "glucose_random"}
    assert any(source["key"] == "ACOG222" for source in body["sources"])
    assert "obstetrician" in body["disclaimer"]


# ── Readings: the new fields ────────────────────────────────────────────────


def readings_url(pregnancy):
    return f"/api/pregnancies/{pregnancy.id}/readings/"


def test_a_reading_accepts_spo2_respiratory_rate_and_glucose_context(client, make_hospital, auth, patient_for):
    hospital = make_hospital("New Fields")
    pregnancy = patient_for(hospital).current_pregnancy
    body = {
        "systolic_bp": 120,
        "diastolic_bp": 80,
        "spo2": 97,
        "respiratory_rate": 16,
        "blood_glucose": 85,
        "glucose_context": "fasting",
        "source": "manual",
    }
    response = post(client, readings_url(pregnancy), body, auth(hospital.admin.email))

    assert response.status_code == 201, response.content
    data = response.json()
    assert (data["spo2"], data["respiratory_rate"], data["glucose_context"]) == ("97.00", "16.00", "fasting")
    assert data["safety_net_level"] == "low"
    assert data["final_source"] in ("model", "safety_net", "both")


def test_glucose_without_a_context_is_stored_as_unknown(client, make_hospital, auth, patient_for):
    hospital = make_hospital("Unknown Context")
    pregnancy = patient_for(hospital).current_pregnancy
    response = post(
        client, readings_url(pregnancy), {"blood_glucose": 130, "source": "manual"}, auth(hospital.admin.email)
    )
    assert response.json()["glucose_context"] == "unknown"


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"glucose_context": "fasting", "systolic_bp": 120, "diastolic_bp": 80}, "glucose_context"),
        ({"spo2": 49}, "spo2"),
        ({"spo2": 101}, "spo2"),
        ({"respiratory_rate": 3}, "respiratory_rate"),
        ({"respiratory_rate": 61}, "respiratory_rate"),
        ({"blood_glucose": 90, "glucose_context": "after_lunch"}, "glucose_context"),
    ],
)
def test_reading_validation(client, make_hospital, auth, patient_for, body, field):
    hospital = make_hospital("Reading Validation")
    pregnancy = patient_for(hospital).current_pregnancy
    response = post(client, readings_url(pregnancy), {**body, "source": "manual"}, auth(hospital.admin.email))
    assert response.status_code == 400
    assert field in response.json()
    if field == "spo2":
        assert response.json()["spo2"] == ["SpO2 must be between 50 and 100 % to be recorded. Please correct it."]


def test_the_risk_endpoint_shows_model_net_and_final(client, make_hospital, auth, patient_for):
    hospital = make_hospital("Risk Fields")
    pregnancy = patient_for(hospital).current_pregnancy
    post(client, readings_url(pregnancy), {"spo2": 92, "source": "manual"}, auth(hospital.admin.email))

    current = client.get(f"/api/pregnancies/{pregnancy.id}/risk/", **auth(hospital.admin.email)).json()["current"]

    assert current["safety_net_level"] == "high"
    assert current["final_risk_level"] == "high"
    assert current["final_source"] in ("safety_net", "both")
    assert current["safety_net_reasons"][0]["metric"] == "spo2"
    assert current["completeness"] == "partial"
    assert "bounds_snapshot" in current and "inputs_used" in current
    assert current["level_changed"] is True


# ── The review queue lists level changes only (D17) ─────────────────────────


def test_the_risk_review_queue_lists_only_level_changes(client, make_hospital, auth, patient_for):
    hospital = make_hospital("Queue Changes")
    admin = auth(hospital.admin.email)
    patient = patient_for(hospital)
    pregnancy = patient.current_pregnancy
    for minutes_ago in (30, 20, 10):
        VitalReading.objects.create(
            pregnancy=pregnancy,
            heart_rate=110,
            source=VitalReading.SOURCE_MANUAL,
            recorded_at=timezone.now() - timedelta(minutes=minutes_ago),
        )
    assert pregnancy.risk_assessments.count() == 3, "every row is still stored"
    changed = pregnancy.risk_assessments.filter(level_changed=True)
    assert changed.count() == 1

    rows = client.get("/api/patients/?workflow=risk_review", **admin).json()["results"]
    assert [row["id"] for row in rows] == [str(patient.id)]
    assert rows[0]["pending_risk_count"] == 1

    # Reviewing the one change empties the queue, though Medium rows remain.
    first = changed.get()
    post(
        client,
        f"/api/pregnancies/{pregnancy.id}/risk/{first.id}/review/",
        {"confirmed_risk_level": "medium"},
        admin,
    )
    assert client.get("/api/patients/?workflow=risk_review", **admin).json()["count"] == 0
    history = client.get(f"/api/pregnancies/{pregnancy.id}/risk/?level_changed=true", **admin).json()["history"]
    assert len(history) == 1


# ── The patient's own risk view ─────────────────────────────────────────────


def test_my_risk_gives_a_plain_reason_and_hides_the_rules(client, make_hospital, auth, patient_for):
    from momcare_platform.core.users.models import Role, User  # noqa: PLC0415

    hospital = make_hospital("My Risk Reason")
    patient = patient_for(hospital)
    user = User.objects.create_user(
        email="ayesha@myrisk.test",
        password="Patient!2026pass",
        organization=hospital.org,
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
    )
    Patient.objects.filter(pk=patient.pk).update(user=user)
    pregnancy = patient.current_pregnancy
    VitalReading.objects.create(
        pregnancy=pregnancy,
        systolic_bp=165,
        diastolic_bp=112,
        source=VitalReading.SOURCE_MANUAL,
        recorded_at=timezone.now(),
    )

    body = client.get(f"/api/pregnancies/{pregnancy.id}/my-risk/", **auth(user.email, "Patient!2026pass")).json()

    assert body["final_risk_level"] == "high"
    assert body["reason"] == "Your blood pressure is very high."
    assert body["contact_care_team"] is True
    assert body["current"]["reason"] == body["reason"]
    flat = json.dumps(body)
    for staff_only in ("safety_net_reasons", "bounds_snapshot", "rule", "ACOG", "model_level", "confidence"):
        assert staff_only not in flat


# ── Onboarding: DOB and first-visit labs (D20) ──────────────────────────────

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
    # Phase 7: strict onboarding needs one emergency contact.
    "emergency_contacts": [{"name": "Bilal Ahmed", "relation": "Husband", "phone": "03007654321"}],
}


def test_onboarding_requires_a_date_of_birth(client, make_hospital, auth):
    hospital = make_hospital("DOB Required")
    body = {k: v for k, v in ONBOARD.items() if k != "date_of_birth"}
    response = post(client, "/api/patients/", body, auth(hospital.admin.email))
    assert response.status_code == 400
    assert "date_of_birth" in response.json()


def test_opening_a_pregnancy_requires_first_visit_labs(client, make_hospital, auth):
    hospital = make_hospital("Labs Required")
    lmp = (timezone.now().date() - timedelta(weeks=12)).isoformat()
    response = post(client, "/api/patients/", {**ONBOARD, "pregnancy": {"lmp": lmp}}, auth(hospital.admin.email))
    assert response.status_code == 400
    assert "first_visit_labs" in response.json()


def test_labs_without_a_pregnancy_are_refused(client, make_hospital, auth):
    hospital = make_hospital("Labs No Pregnancy")
    response = post(
        client, "/api/patients/", {**ONBOARD, "first_visit_labs": FIRST_VISIT_LABS}, auth(hospital.admin.email)
    )
    assert response.status_code == 400
    assert "first_visit_labs" in response.json()


def test_first_visit_labs_become_the_first_carried_values(client, make_hospital, auth):
    hospital = make_hospital("Labs Carried")
    admin = auth(hospital.admin.email)
    lmp = (timezone.now().date() - timedelta(weeks=12)).isoformat()
    labs = {"hemoglobin": "9.5", "blood_glucose": "88", "glucose_context": "fasting"}
    response = post(client, "/api/patients/", {**ONBOARD, "pregnancy": {"lmp": lmp}, "first_visit_labs": labs}, admin)
    assert response.status_code == 201, response.content
    pregnancy = Patient.objects.get(pk=response.json()["id"]).current_pregnancy

    first = pregnancy.readings.get()
    assert first.recorded_by == hospital.admin
    assert (str(first.hemoglobin), first.glucose_context) == ("9.50", "fasting")

    later = post(client, readings_url(pregnancy), {"systolic_bp": 118, "diastolic_bp": 76, "source": "manual"}, admin)
    assessment = RiskAssessment.objects.get(reading_id=later.json()["id"])
    assert assessment.inputs_used["hemoglobin"]["value"] == 9.5
    assert assessment.inputs_used["hemoglobin"]["carried_forward"] is True
    assert assessment.inputs_used["blood_glucose"]["value"] == 88.0
    assert assessment.inputs_used["age"]["source"] == "date_of_birth"


@pytest.mark.parametrize(
    "labs",
    [
        {"hemoglobin": "1", "blood_glucose": "88", "glucose_context": "fasting"},
        {"hemoglobin": "11", "blood_glucose": "900", "glucose_context": "fasting"},
        {"hemoglobin": "11", "blood_glucose": "88"},
        {
            "hemoglobin": "11",
            "blood_glucose": "88",
            "glucose_context": "fasting",
            "measured_at": "2999-01-01T00:00:00Z",
        },
    ],
)
def test_first_visit_labs_are_validated(client, make_hospital, auth, labs):
    hospital = make_hospital("Labs Validated")
    lmp = (timezone.now().date() - timedelta(weeks=12)).isoformat()
    response = post(
        client,
        "/api/patients/",
        {**ONBOARD, "pregnancy": {"lmp": lmp}, "first_visit_labs": labs},
        auth(hospital.admin.email),
    )
    assert response.status_code == 400
    assert "first_visit_labs" in response.json()


def test_with_strict_onboarding_off_dob_and_labs_are_optional(client, make_hospital, auth, settings):
    # Production keeps this off until the portal sends the new fields, so the live
    # onboarding form keeps working; the missing inputs are then partial, not normal.
    settings.MOMCARE_STRICT_ONBOARDING = False
    hospital = make_hospital("Lenient Onboarding")
    lmp = (timezone.now().date() - timedelta(weeks=12)).isoformat()
    body = {k: v for k, v in ONBOARD.items() if k != "date_of_birth"}
    response = post(client, "/api/patients/", {**body, "pregnancy": {"lmp": lmp}}, auth(hospital.admin.email))
    assert response.status_code == 201, response.content
