"""The patient app's home in one call (Phase 8, MC-036, MC-004)."""

from __future__ import annotations

from django.conf import settings
from django.utils import timezone

from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.vitals.models import VitalReading


def test_home_for_an_enrolled_mother(client, clinic):
    body = client.get("/api/my-home/", **clinic.mother_auth).json()
    assert body["enrolled"] is True
    assert body["pregnancy"]["id"] == str(clinic.pregnancy.pk)
    assert body["pregnancy"]["week"] == 20
    # No reading yet: absent, never a normal-looking default.
    assert body["latest_vitals"] is None and body["risk"] is None
    assert body["band"] == {"device": None, "open_notices": 0}
    assert set(body["today"]) >= {
        "medicines",
        "appointments_today",
        "next_appointment",
        "exercise",
        "pending_lab_reviews",
    }
    assert body["tips"]
    # MC-004: the baseline is not complete until the doctor enters it.
    profile = body["profile"]
    assert profile["complete"] is False
    assert profile["message"] == "Visit your doctor to complete your profile."
    missing = {m["field"] for m in profile["missing"]}
    assert {"blood_group", "hemoglobin", "blood_glucose", "gravida"} <= missing
    assert "date_of_birth" not in missing and "edd" not in missing


def test_home_shows_her_latest_vitals_with_labels_and_risk(client, clinic):
    VitalReading.objects.create(
        pregnancy=clinic.pregnancy,
        recorded_at=timezone.now(),
        source=VitalReading.SOURCE_MANUAL,
        systolic_bp=118,
        diastolic_bp=76,
        heart_rate=82,
        hemoglobin="11.8",
        blood_glucose="88",
        glucose_context="fasting",
    )
    body = client.get("/api/my-home/", **clinic.mother_auth).json()
    assert body["latest_vitals"]["reading"]["systolic_bp"] is not None
    assert "device" not in body["latest_vitals"]["reading"]
    assert "blood_pressure" in body["latest_vitals"]["status_labels"]
    assert body["risk"]["level"] in ("low", "medium", "high") and body["risk"]["reason"]
    missing = {m["field"] for m in body["profile"]["missing"]}
    assert "hemoglobin" not in missing and "blood_glucose" not in missing


def test_baseline_complete_and_the_staff_side_shows_the_same_flag(client, clinic):
    patient = clinic.patient
    patient.blood_group = "O+"
    patient.save(update_fields=["blood_group"])
    clinic.pregnancy.gravida = 2
    clinic.pregnancy.para = 1
    clinic.pregnancy.save(update_fields=["gravida", "para"])
    VitalReading.objects.create(
        pregnancy=clinic.pregnancy,
        recorded_at=timezone.now(),
        source=VitalReading.SOURCE_MANUAL,
        hemoglobin="11.8",
        blood_glucose="88",
        glucose_context="fasting",
    )
    assert client.get("/api/my-home/", **clinic.mother_auth).json()["profile"] == {
        "complete": True,
        "missing": [],
        "message": None,
    }
    detail = client.get(f"/api/patients/{patient.pk}/", **clinic.nurse_auth).json()
    assert detail["clinical_baseline"]["complete"] is True


def test_home_before_enrolment_and_for_staff(client, clinic, auth):
    user = User.objects.create_user(
        email="newcomer@clinic.test",
        password="MotherPass!2026",
        first_name="Nida",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
    )
    user.is_email_verified = True
    user.save()
    body = client.get("/api/my-home/", **auth(user.email, "MotherPass!2026")).json()
    assert body["enrolled"] is False and body["unread_notifications"] == 0
    assert client.get("/api/my-home/", **clinic.nurse_auth).status_code == 403
