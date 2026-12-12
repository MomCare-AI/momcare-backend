"""Phase 9: who may use the console, and what it never shows.

Every console endpoint is platform-admin only (other roles 403, anonymous
401) and returns organisation/account data and counts -- never a patient's
clinical data. The last test walks every GET endpoint with a hospital full of
clinical data and asserts no clinical key or value appears anywhere.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.apps import apps
from django.conf import settings
from django.utils import timezone

from momcare_platform.core.organization.models import Organization, OrganizationDeactivationRequest
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.platform_admin.tests.conftest import CONSOLE, post

pytestmark = pytest.mark.django_db

HIGH_READING = {
    "age": 35,
    "systolic_bp": 185,
    "diastolic_bp": 125,
    "body_temp_f": 103.0,
    "heart_rate": 130,
    "hemoglobin": 6.0,
    "blood_glucose": 250,
    "stress_score": 9,
    "phys_activity_score": 1,
}

# Keys that only clinical data would carry. None may appear in a console response.
CLINICAL_KEYS = {
    "systolic_bp",
    "diastolic_bp",
    "heart_rate",
    "hemoglobin",
    "blood_glucose",
    "body_temp_f",
    "spo2",
    "risk_level",
    "final_risk_level",
    "confidence",
    "readings",
    "reading",
    "vitals",
    "risk",
    "alerts",
    "pregnancy",
    "pregnancies",
    "edd",
    "lmp",
    "gestational_age",
    "date_of_birth",
    "national_id",
    "mrn",
    "patient",
    "patients_list",
    "medical_history",
    "allergies",
    "symptoms",
    "lab_results",
    "documents",
    "notes",
}


def _keys(value, found=None) -> set[str]:
    found = set() if found is None else found
    if isinstance(value, dict):
        for key, inner in value.items():
            found.add(key)
            _keys(inner, found)
    elif isinstance(value, list):
        for inner in value:
            _keys(inner, found)
    return found


@pytest.fixture
def clinical_hospital(make_hospital, make_staff):
    """An approved hospital with a patient, a High reading, its risk row and alert."""
    hospital = make_hospital("Clinical Data Hospital")
    make_staff(hospital.org, settings.ROLE_PROVIDER, "doctor@clinical.test")
    patient = onboard_patient(
        organization=hospital.org,
        patient_data={
            "first_name": "Zarghuna",
            "last_name": "Uniquename",
            "date_of_birth": timezone.now().date() - timedelta(days=365 * 29),
            "national_id": "35202-1234567-1",
        },
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=20)},
    )
    vital_reading = apps.get_model("monitoring", "VitalReading")
    vital_reading.objects.create(
        pregnancy=patient.current_pregnancy,
        source=vital_reading.SOURCE_MANUAL,
        recorded_at=timezone.now() - timedelta(minutes=3),
        **HIGH_READING,
    )
    OrganizationDeactivationRequest.objects.create(organization=hospital.org, reason="Merging with a group")
    return hospital


def _console_get_urls(org_id, user_id, request_id) -> list[str]:
    return [
        f"{CONSOLE}/overview/",
        f"{CONSOLE}/applications/",
        f"{CONSOLE}/hospitals/",
        f"{CONSOLE}/hospitals/{org_id}/",
        f"{CONSOLE}/hospitals/{org_id}/license-image/",
        f"{CONSOLE}/organizations/",
        f"{CONSOLE}/organizations/{org_id}/",
        f"{CONSOLE}/deactivation-requests/",
        f"{CONSOLE}/deactivation-requests/{request_id}/",
        f"{CONSOLE}/activity/",
        f"{CONSOLE}/users/",
        f"{CONSOLE}/users/{user_id}/",
        f"{CONSOLE}/system-health/",
        f"{CONSOLE}/settings/",
    ]


def _console_post_urls(org_id, user_id, request_id) -> list[str]:
    urls = [f"{CONSOLE}/hospitals/{org_id}/{a}/" for a in ("approve", "reject", "suspend", "reactivate")]
    urls += [f"{CONSOLE}/deactivation-requests/{request_id}/{a}/" for a in ("approve", "dismiss")]
    urls += [
        f"{CONSOLE}/users/{user_id}/{a}/" for a in ("suspend", "reactivate", "force-password-reset", "revoke-sessions")
    ]
    return urls


def test_no_console_response_carries_clinical_data(client, root, clinical_hospital):
    """The rule the roadmap sets for Phase 9: aggregates only, never patient data."""
    org = clinical_hospital.org
    patient_user_id = clinical_hospital.admin.pk
    deactivation = OrganizationDeactivationRequest.objects.get(organization=org)
    # Some activity, so the activity feed has rows to show.
    post(client, f"{CONSOLE}/deactivation-requests/{deactivation.pk}/dismiss/", root, {"note": "Talk first."})

    for url in _console_get_urls(org.pk, patient_user_id, deactivation.pk):
        response = client.get(url, **root)
        assert response.status_code == 200, (url, response.content)
        body = response.json()
        leaked = _keys(body) & CLINICAL_KEYS
        assert not leaked, (url, leaked)
        text = json.dumps(body)
        for value in ("Zarghuna", "Uniquename", "35202-1234567-1"):
            assert value not in text, (url, value)

    # Aggregates are there, as bare numbers.
    overview = client.get(f"{CONSOLE}/overview/", **root).json()
    assert overview["activity"]["active_patients"] == 1
    assert overview["activity"]["readings_today"] == 1
    assert overview["activity"]["alerts_today"] >= 1
    detail = client.get(f"{CONSOLE}/hospitals/{org.pk}/", **root).json()
    assert detail["counts"]["patients"] == 1


ROLE_ACCOUNTS = ["hospital_admin", "provider", "nurse", "care_manager", "patient"]


@pytest.fixture
def every_role(make_hospital, make_staff, auth):
    hospital = make_hospital("Role Check Hospital")
    headers = {"hospital_admin": auth(hospital.admin.email)}
    for role in ("provider", "nurse", "care_manager"):
        user = make_staff(hospital.org, role, f"{role}@rolecheck.test")
        headers[role] = auth(user.email)
    patient_user = make_staff(hospital.org, settings.ROLE_PATIENT, "mother@rolecheck.test")
    patient_user.is_email_verified = True
    patient_user.save(update_fields=["is_email_verified"])
    headers["patient"] = auth(patient_user.email)
    return hospital, headers


@pytest.mark.parametrize("role", ROLE_ACCOUNTS)
def test_every_other_role_is_refused_everywhere(client, every_role, make_hospital, role):
    hospital, headers = every_role
    target = make_hospital("Target Hospital", status="pending")
    request = OrganizationDeactivationRequest.objects.create(organization=hospital.org)
    user_id = hospital.admin.pk

    for url in _console_get_urls(target.org.pk, user_id, request.pk):
        assert client.get(url, **headers[role]).status_code == 403, url
    for url in _console_post_urls(target.org.pk, user_id, request.pk):
        assert post(client, url, headers[role], {"note": "x", "reason": "x"}).status_code == 403, url

    target.org.refresh_from_db()
    assert target.org.status == Organization.STATUS_PENDING
    assert not PlatformAuditLog.objects.exists()


def test_anonymous_is_401(client, make_hospital):
    target = make_hospital("Anon Target", status="pending")
    for url in _console_get_urls(target.org.pk, target.admin.pk, target.org.pk):
        assert client.get(url).status_code == 401, url
    assert post(client, f"{CONSOLE}/hospitals/{target.org.pk}/approve/", {}).status_code == 401


def test_a_failed_console_request_leaves_no_bypass_behind(client, root, make_hospital):
    """A 4xx raised inside the console's bypass (DRF marks the transaction for
    rollback: here a note over the length limit) must answer 400, not 500, and
    must not leave RLS bypassed for the rest of the transaction. So must a
    refusal the view answers itself (an invalid transition)."""
    from django.db import connection  # noqa: PLC0415

    pending = make_hospital("Bypass Leak", status="pending")
    rejected = make_hospital("Bypass Leak Rejected", status="rejected")
    too_long = post(client, f"{CONSOLE}/hospitals/{pending.org.pk}/approve/", root, {"note": "x" * 2001})
    assert too_long.status_code == 400
    assert post(client, f"{CONSOLE}/hospitals/{rejected.org.pk}/approve/", root).status_code == 400
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('app.rls_bypass', true)")
        assert (cursor.fetchone()[0] or "") != "on"
    pending.org.refresh_from_db()
    assert pending.org.status == "pending"


# ── Deactivation requests ────────────────────────────────────────────────────


def test_deactivation_request_approve_deactivates_and_locks_out(client, root, make_hospital, auth):
    hospital = make_hospital("Closing Hospital")
    admin_headers = auth(hospital.admin.email)
    request = OrganizationDeactivationRequest.objects.create(
        organization=hospital.org, requested_by=hospital.admin, reason="Closing the clinic."
    )

    listing = client.get(f"{CONSOLE}/deactivation-requests/?status=pending", **root).json()
    assert [row["id"] for row in listing["results"]] == [str(request.pk)]
    assert listing["results"][0]["organization"]["name"] == "Closing Hospital"

    response = post(client, f"{CONSOLE}/deactivation-requests/{request.pk}/approve/", root, {"note": "Confirmed."})
    assert response.status_code == 200
    assert response.json()["status"] == "approved"
    hospital.org.refresh_from_db()
    assert hospital.org.is_active is False
    assert client.get("/api/organization/me/", **admin_headers).status_code == 401

    again = post(client, f"{CONSOLE}/deactivation-requests/{request.pk}/dismiss/", root)
    assert again.status_code == 400
    assert again.json()["code"] == "already_decided"
    assert PlatformAuditLog.objects.filter(action="deactivation_request.approve").count() == 1


def test_deactivation_request_dismiss_keeps_the_hospital(client, root, make_hospital):
    hospital = make_hospital("Staying Hospital")
    request = OrganizationDeactivationRequest.objects.create(organization=hospital.org, reason="Unsure")
    response = post(client, f"{CONSOLE}/deactivation-requests/{request.pk}/dismiss/", root, {"note": "Spoke to them."})
    assert response.status_code == 200
    assert response.json()["status"] == "dismissed"
    assert response.json()["review_note"] == "Spoke to them."
    hospital.org.refresh_from_db()
    assert hospital.org.is_active is True


# ── Activity, directory, overview, health ───────────────────────────────────


def test_activity_lists_every_platform_decision_and_filters(client, root, make_hospital):
    a = make_hospital("Activity A", status="pending")
    b = make_hospital("Activity B", status="pending")
    post(client, f"{CONSOLE}/hospitals/{a.org.pk}/approve/", root, {"note": "Fine."})
    post(client, f"{CONSOLE}/hospitals/{b.org.pk}/reject/", root, {"note": "No licence."})
    post(client, f"{CONSOLE}/hospitals/{a.org.pk}/suspend/", root, {"note": "Complaint."})

    body = client.get(f"{CONSOLE}/activity/", **root).json()
    assert [row["action"] for row in body["results"]] == ["hospital.suspend", "hospital.reject", "hospital.approve"]
    first = body["results"][0]
    assert first["actor_email"] == "root@momcare.test"
    assert first["organization_name"] == "Activity A"
    assert first["organization_type"] == "hospital"
    assert first["metadata"]["from_status"] == "approved"

    assert client.get(f"{CONSOLE}/activity/?action=hospital.reject", **root).json()["count"] == 1
    assert client.get(f"{CONSOLE}/activity/?action=hospital", **root).json()["count"] == 3
    assert client.get(f"{CONSOLE}/activity/?organization={a.org.pk}", **root).json()["count"] == 2
    assert client.get(f"{CONSOLE}/activity/?search=No licence", **root).json()["count"] == 1
    tomorrow = (timezone.now() + timedelta(days=1)).date().isoformat()
    assert client.get(f"{CONSOLE}/activity/?since={tomorrow}", **root).json()["count"] == 0
    # Well formed but impossible: ignored like any unreadable value (it was a 500).
    assert client.get(f"{CONSOLE}/activity/?since=2026-02-30", **root).json()["count"] == 3
    assert client.get(f"{CONSOLE}/activity/?until=2026-12-11T25:00:00Z", **root).status_code == 200
    # A bare "until" date includes that whole day (it was read as its midnight).
    today = timezone.localdate().isoformat()
    assert client.get(f"{CONSOLE}/activity/?until={today}", **root).json()["count"] == 3
    # 9999-12-31 plus one day would overflow: ignored, never a 500.
    assert client.get(f"{CONSOLE}/activity/?until=9999-12-31", **root).status_code == 200
    assert client.get(f"{CONSOLE}/activity/export/?until=9999-12-31", **root).status_code != 500


def test_directory_lists_live_and_suspended_with_counts(client, root, make_hospital, make_staff):
    live = make_hospital("Directory Live")
    make_staff(live.org, settings.ROLE_NURSE, "nurse@directory.test")
    make_hospital("Directory Suspended", status="suspended")
    make_hospital("Directory Pending", status="pending")
    make_hospital("Directory Rejected", status="rejected")

    body = client.get(f"{CONSOLE}/organizations/?ordering=name", **root).json()
    assert [row["name"] for row in body["results"]] == ["Directory Live", "Directory Suspended"]
    assert body["results"][0]["staff_total"] == 1
    assert body["results"][0]["organization_type"] == "hospital"
    body = client.get(f"{CONSOLE}/organizations/?status=suspended", **root).json()
    assert [row["name"] for row in body["results"]] == ["Directory Suspended"]


def test_overview_counts_hospitals_by_status_and_growth(client, root, make_hospital):
    make_hospital("O Pending", status="pending")
    make_hospital("O Approved")
    make_hospital("O Rejected", status="rejected")

    body = client.get(f"{CONSOLE}/overview/", **root).json()
    assert body["hospitals"]["pending"] == 1
    assert body["hospitals"]["approved"] == 1
    assert body["hospitals"]["rejected"] == 1
    assert body["hospitals"]["total"] == 3
    assert body["pending_applications"] == 1
    # Phase 10A: NGO applications by status (none in this test).
    assert body["ngos"]["total"] == 0
    assert len(body["growth"]) == 12
    assert body["growth"][-1]["month"] == timezone.now().strftime("%Y-%m")
    assert body["growth"][-1]["hospitals_registered"] == 3
    assert len(body["recent_applications"]) == 3


def test_system_health_reports_each_part(client, root):
    body = client.get(f"{CONSOLE}/system-health/", **root).json()
    assert body["database"]["status"] == "ok"
    assert body["background_jobs"] == "inline"
    assert body["queues"] == "not configured"
    assert body["worker"]["state"] == "not configured"
    assert body["ocr_worker"]["state"] == "not configured"
    assert set(body["escalation"]) == {"state", "last_seen_at", "age_seconds"}
    assert "configured" in body["ai_provider"]
    assert body["errors"]["recent_count"] is None
    assert body["recent_failures"] == {"window_hours": 24, "emails_failed": 0, "ocr_jobs_failed": 0}


def test_settings_are_read_only_switches(client, root):
    body = client.get(f"{CONSOLE}/settings/", **root).json()
    assert body["platform_admin_mfa_required"] is False
    assert post(client, f"{CONSOLE}/settings/", root).status_code == 405
