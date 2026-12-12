"""Phase 13 data rights: her data export and the account-closure flow."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.db import connection
from django.utils import timezone

from momcare_platform.core.media import services as media_services
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.tests.fixtures import MOTHER_PASSWORD, enrolled_mother
from momcare_platform.core.organization.models import AuditLog
from momcare_platform.core.patients.consents import record_consent
from momcare_platform.core.patients.models import Patient, PatientProfile
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users.models import AuthSession, Role, User
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import count_as, probe_role
from momcare_platform.modules.pregnancy.privacy.models import AccountClosureRequest, PatientDataExport
from momcare_platform.modules.pregnancy.transfers.tests.conftest import record_reading
from momcare_platform.modules.pregnancy.vitals.models import Device

EXPORT = "/api/my-data-export/"
CLOSURE = "/api/my-account/closure/"
CLOSURES = "/api/account-closures/"
CONSOLE = "/api/platform-admin/account-closures/"


def post(client, url, headers, body=None):
    return client.post(url, data=body or {}, content_type="application/json", **headers)


@pytest.fixture
def people(make_hospital, make_staff, auth):
    a = make_hospital("Rights Hospital")
    b = make_hospital("Elsewhere Hospital")
    provider = make_staff(a.org, settings.ROLE_PROVIDER, "provider@rights.test")
    mother = enrolled_mother(a.org, "mother@rights.test")
    other = enrolled_mother(b.org, "mother@elsewhere.test", first_name="Sana")
    mother.refresh_from_db()
    other.refresh_from_db()
    band = Device.objects.create(organization=a.org, serial_number="RIGHTS-BAND-1")
    reading = record_reading(mother.current_pregnancy, heart_rate=88, systolic_bp=120, diastolic_bp=80)
    reading.device = band
    reading.save(update_fields=["device"])
    record_reading(other.current_pregnancy)  # High: an alert at the other hospital
    record_consent(
        purpose="family_alerts", status="granted", recorded_by=mother.user, recorded_via="patient_app", patient=mother
    )
    newcomer = User.objects.create_user(
        email="newcomer@rights.test",
        password=MOTHER_PASSWORD,
        first_name="Nida",
        last_name="Aslam",
        phone="03001112233",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
    )
    PatientProfile.objects.create(user=newcomer, national_id="3520299999991")
    User.objects.create_user(
        email="root@rights.test",
        password="TestPass!2026",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )
    return SimpleNamespace(
        a=a,
        b=b,
        mother=mother,
        other=other,
        newcomer=newcomer,
        band=band,
        mother_auth=auth("mother@rights.test", MOTHER_PASSWORD),
        other_auth=auth("mother@elsewhere.test", MOTHER_PASSWORD),
        newcomer_auth=auth("newcomer@rights.test", MOTHER_PASSWORD),
        admin_auth=auth(a.admin.email),
        b_admin_auth=auth(b.admin.email),
        provider_auth=auth(provider.email),
        root_auth=auth("root@rights.test"),
    )


def _download(client, payload) -> dict:
    url = payload["download"]["url"].replace("http://testserver", "")
    response = client.get(url)
    assert response.status_code == 200
    assert response["Content-Disposition"].startswith("attachment;")
    return json.loads(b"".join(response.streaming_content))


# ── Data export ──────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_her_export_holds_her_record_and_nobody_elses(client, people):
    response = post(client, EXPORT, people.mother_auth)
    assert response.status_code == 202, response.content
    body = response.json()
    assert body["status"] == "ready"  # no broker: built inline
    assert body["sections"]["readings"] == 1
    assert body["download"]["expires_in"] == settings.MOMCARE_MEDIA_LINK_MAX_AGE
    data = _download(client, body)
    assert data["format"] == "momcare-patient-data-export"
    assert data["account"]["email"] == "mother@rights.test"
    assert [r["heart_rate"] for r in data["readings"]] == ["88.00"]
    assert "device" not in data["readings"][0] and "device_id" not in data["readings"][0]
    assert data["hospital_records"][0]["hospital"] == "Rights Hospital"
    assert {c["purpose"] for c in data["consents"]} == {"family_alerts"}
    assert data["risk_counts"] and data["risk_changes"][0]["reason"]
    text = json.dumps(data)
    # Nothing of the other mother, the band's serial, or staff review internals.
    assert "Sana" not in text and str(people.other.pk) not in text
    assert people.band.serial_number not in text and str(people.band.pk) not in text
    assert "safety_net_metrics" not in text and "confidence" not in text
    # The asset is nobody's document: no hospital, no patient.
    asset = MediaAsset.objects.get(category=MediaAsset.CATEGORY_DATA_EXPORT)
    assert (asset.organization_id, asset.patient_id) == (None, None)
    # Audited: the request, the link, the download.
    assert AuditLog.objects.filter(resource="data-export", user=people.mother.user).exists()
    assert AuditLog.objects.filter(resource="media-asset", resource_id=str(asset.pk)).count() == 2


@pytest.mark.django_db
def test_get_returns_the_latest_and_only_her_own(client, people):
    assert client.get(EXPORT, **people.mother_auth).status_code == 404
    post(client, EXPORT, people.mother_auth)
    assert client.get(EXPORT, **people.mother_auth).json()["status"] == "ready"
    # Another mother sees none of it.
    assert client.get(EXPORT, **people.other_auth).status_code == 404


@pytest.mark.django_db
def test_a_woman_no_hospital_has_yet_can_export_her_account(client, people):
    response = post(client, EXPORT, people.newcomer_auth)
    assert response.status_code == 202
    data = _download(client, response.json())
    assert data["account"]["first_name"] == "Nida"
    assert data["profile"]["national_id"] == "3520299999991"
    assert data["readings"] == [] and data["hospital_records"] == []


@pytest.mark.django_db
def test_staff_cannot_use_her_export(client, people):
    assert post(client, EXPORT, people.provider_auth).status_code == 403
    assert client.get(EXPORT, **people.admin_auth).status_code == 403


@pytest.mark.django_db
def test_one_export_in_flight_at_a_time(client, people):
    PatientDataExport.objects.create(user=people.mother.user, organization=people.a.org)
    response = post(client, EXPORT, people.mother_auth)
    assert response.status_code == 409
    assert response.json()["code"] == "export_in_progress"


@pytest.mark.django_db
def test_the_file_expires(client, people):
    body = post(client, EXPORT, people.mother_auth).json()
    later = timezone.now() + timedelta(hours=settings.MOMCARE_DATA_EXPORT_HOURS, minutes=1)
    assert media_services.cleanup(now=later)["expired"] == 1
    again = client.get(EXPORT, **people.mother_auth).json()
    assert again["status"] == "expired" and again["download"] is None
    url = body["download"]["url"].replace("http://testserver", "")
    assert client.get(url).status_code == 404


@pytest.mark.django_db
def test_the_worker_task_builds_a_queued_export(people):
    from momcare_platform.modules.pregnancy.privacy.tasks import build_data_export_task  # noqa: PLC0415

    export = PatientDataExport.objects.create(user=people.mother.user, organization=people.a.org)
    build_data_export_task(str(export.pk))
    export.refresh_from_db()
    assert export.status == "ready" and export.section_counts["readings"] == 1


@pytest.mark.django_db
def test_a_failure_is_reported_not_raised(client, people, monkeypatch):
    from momcare_platform.modules.pregnancy.privacy import data_export  # noqa: PLC0415

    def boom(user):
        raise RuntimeError("database went away")

    monkeypatch.setattr(data_export, "build_sections", boom)
    response = post(client, EXPORT, people.mother_auth)
    assert response.status_code == 202
    assert response.json()["status"] == "failed" and response.json()["download"] is None


@pytest.mark.django_db
def test_the_v1_alias_serves_the_same_endpoint_and_is_audited(client, people):
    response = post(client, "/api/v1/my-data-export/", people.mother_auth)
    assert response.status_code == 202
    assert client.get("/api/v1/my-data-export/", **people.mother_auth).json()["id"] == response.json()["id"]
    # Signed links keep the canonical /api/... and /media/... form.
    assert "/api/v1/" not in response.json()["download"]["url"]
    assert AuditLog.objects.filter(resource="my-data-export", endpoint="/api/v1/my-data-export/").exists()
    patient_id = people.mother.pk
    assert client.get(f"/api/v1/patients/{patient_id}/", **people.admin_auth).status_code == 200
    row = AuditLog.objects.filter(endpoint=f"/api/v1/patients/{patient_id}/").get()
    assert (row.resource, row.resource_id) == ("patients", str(patient_id))


# ── Account closure: her side ────────────────────────────────────────────────


@pytest.mark.django_db
def test_she_asks_once_and_sees_where_it_stands(client, people):
    assert client.get(CLOSURE, **people.mother_auth).status_code == 404
    refused = post(client, CLOSURE, people.mother_auth, {"reason": "Moving abroad", "confirm": False})
    assert refused.status_code == 400
    response = post(client, CLOSURE, people.mother_auth, {"reason": "Moving abroad", "confirm": True})
    assert response.status_code == 201, response.content
    assert response.json()["status"] == "pending"
    assert response.json()["decided_by"] == "your hospital"
    again = post(client, CLOSURE, people.mother_auth, {"confirm": True})
    assert again.status_code == 409 and again.json()["code"] == "already_pending"
    assert client.get(CLOSURE, **people.mother_auth).json()["reason"] == "Moving abroad"
    closure = AccountClosureRequest.objects.get(user=people.mother.user)
    assert closure.organization_id == people.a.org.id
    assert AuditLog.objects.filter(resource="account-closure", resource_id=str(closure.pk), action="CREATE").exists()


@pytest.mark.django_db
def test_staff_cannot_ask_to_close_through_her_endpoint(client, people):
    assert post(client, CLOSURE, people.provider_auth, {"confirm": True}).status_code == 403


# ── Account closure: the hospital decides ────────────────────────────────────


@pytest.fixture
def asked(client, people):
    post(client, CLOSURE, people.mother_auth, {"reason": "Moving abroad", "confirm": True})
    post(client, CLOSURE, people.other_auth, {"confirm": True})
    post(client, CLOSURE, people.newcomer_auth, {"confirm": True})
    return SimpleNamespace(
        mine=AccountClosureRequest.objects.get(user=people.mother.user),
        theirs=AccountClosureRequest.objects.get(user=people.other.user),
        nobodys=AccountClosureRequest.objects.get(user=people.newcomer),
    )


@pytest.mark.django_db
def test_the_hospital_admin_lists_only_its_own(client, people, asked):
    body = client.get(CLOSURES, **people.admin_auth).json()
    assert [r["id"] for r in body["results"]] == [str(asked.mine.pk)]
    assert body["results"][0]["patient"]["id"] == str(people.mother.pk)
    assert body["results"][0]["account"]["email"] == "mother@rights.test"
    assert client.get(f"{CLOSURES}?status=completed", **people.admin_auth).json()["count"] == 0
    for url in (f"{CLOSURES}{asked.theirs.pk}/", f"{CLOSURES}{asked.nobodys.pk}/"):
        assert client.get(url, **people.admin_auth).status_code == 404
    assert post(client, f"{CLOSURES}{asked.theirs.pk}/complete/", people.admin_auth).status_code == 404
    assert post(client, f"{CLOSURES}{asked.theirs.pk}/reject/", people.admin_auth, {"reason": "x"}).status_code == 404


@pytest.mark.django_db
def test_only_the_hospital_admin_decides(client, people, asked):
    assert client.get(CLOSURES, **people.provider_auth).status_code == 403
    assert post(client, f"{CLOSURES}{asked.mine.pk}/complete/", people.provider_auth).status_code == 403
    assert client.get(CLOSURES, **people.mother_auth).status_code == 403


@pytest.mark.django_db
def test_completing_removes_the_login_and_keeps_the_record(client, people, asked):
    her = people.mother.user
    assert AuthSession.objects.filter(user=her, revoked_at__isnull=True).exists()
    response = post(client, f"{CLOSURES}{asked.mine.pk}/complete/", people.admin_auth, {"note": "Confirmed by phone"})
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "completed" and body["summary"]["clinical_record"] == "retained"
    her.refresh_from_db()
    assert not her.is_active and not her.has_usable_password()
    assert her.email.endswith("@closed.momcare.invalid")
    assert (her.first_name, her.last_name, her.phone, her.date_of_birth) == ("", "", None, None)
    assert not AuthSession.objects.filter(user=her, revoked_at__isnull=True).exists()
    # Her token stops working at once; she cannot sign in again.
    assert client.get(CLOSURE, **people.mother_auth).status_code == 401
    login = post(client, "/api/auth/login/", {}, {"email": "mother@rights.test", "password": MOTHER_PASSWORD})
    assert login.status_code in (400, 401)
    # The hospital's medical record is untouched.
    patient = Patient.objects.get(pk=people.mother.pk)
    assert patient.first_name == "Ayesha" and patient.user_id == her.pk
    assert patient.current_pregnancy.readings.count() == 1
    assert AuditLog.objects.filter(
        resource="account-closure", resource_id=str(asked.mine.pk), action="UPDATE"
    ).exists()
    # Decided once.
    again = post(client, f"{CLOSURES}{asked.mine.pk}/reject/", people.admin_auth, {"reason": "Too late"})
    assert again.status_code == 409


@pytest.mark.django_db
def test_rejecting_needs_a_reason_she_then_reads(client, people, asked):
    assert post(client, f"{CLOSURES}{asked.mine.pk}/reject/", people.admin_auth, {"reason": ""}).status_code == 400
    response = post(
        client, f"{CLOSURES}{asked.mine.pk}/reject/", people.admin_auth, {"reason": "Please call us first."}
    )
    assert response.status_code == 200
    mine = client.get(CLOSURE, **people.mother_auth).json()
    assert mine["status"] == "rejected" and mine["decision_note"] == "Please call us first."
    people.mother.user.refresh_from_db()
    assert people.mother.user.is_active


# ── Account closure: the platform admin decides for women with no hospital ───


@pytest.mark.django_db
def test_the_console_sees_only_requests_with_no_hospital(client, people, asked):
    body = client.get(CONSOLE, **people.root_auth).json()
    assert [r["id"] for r in body["results"]] == [str(asked.nobodys.pk)]
    assert client.get(f"{CONSOLE}{asked.mine.pk}/", **people.root_auth).status_code == 404
    assert post(client, f"{CONSOLE}{asked.mine.pk}/complete/", people.root_auth).status_code == 404
    assert client.get(CONSOLE, **people.admin_auth).status_code == 403


@pytest.mark.django_db
def test_the_console_completes_and_is_audited(client, people, asked):
    response = post(client, f"{CONSOLE}{asked.nobodys.pk}/complete/", people.root_auth)
    assert response.status_code == 200, response.content
    people.newcomer.refresh_from_db()
    assert not people.newcomer.is_active
    assert PatientProfile.objects.get(user=people.newcomer).national_id is None
    log = PlatformAuditLog.objects.get(action="user.account_closure.complete")
    assert log.target_id == str(people.newcomer.pk)


# ── Tenancy inside Postgres ─────────────────────────────────────────────────


@pytest.mark.django_db
def test_both_tables_are_fail_closed(client, people, asked):
    post(client, EXPORT, people.mother_auth)
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        closures = "privacy_accountclosurerequest"
        assert count_as(cursor, role, closures, org=people.a.org.id) == 1
        assert count_as(cursor, role, closures, org=people.b.org.id) == 1
        assert count_as(cursor, role, closures) == 0  # not even the no-hospital one
        exports = "privacy_patientdataexport"
        assert count_as(cursor, role, exports, org=people.a.org.id) == 1
        assert count_as(cursor, role, exports, org=people.b.org.id) == 0
        assert count_as(cursor, role, exports) == 0


@pytest.mark.django_db
@pytest.mark.parametrize("decide", ["complete", "reject"])
def test_the_console_cannot_decide_a_request_a_hospital_took_over_meanwhile(people, asked, decide):
    """The console found it with no hospital; her enrolment then moved it to
    one. Re-checked under the lock: the console closed an enrolled woman's account."""
    from momcare_platform.modules.pregnancy.privacy import closure as closure_service  # noqa: PLC0415

    root = User.objects.get(email="root@rights.test")
    AccountClosureRequest.objects.filter(pk=asked.nobodys.pk).update(organization=people.a.org)
    with pytest.raises(closure_service.ClosureError) as refused:
        if decide == "complete":
            closure_service.complete_closure(asked.nobodys.pk, by=root, expected_organization_id=None)
        else:
            closure_service.reject_closure(asked.nobodys.pk, by=root, reason="No.", expected_organization_id=None)

    assert refused.value.status == 404
    assert AccountClosureRequest.objects.get(pk=asked.nobodys.pk).status == AccountClosureRequest.STATUS_PENDING
