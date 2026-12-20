"""Phase 23 (design A7): bulk onboarding by CSV. Every row through the single
endpoints' serializers and services; the dry run calls no service; the report
never echoes a value."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.apps import apps
from django.conf import settings
from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from momcare_platform.core.bulk_import import services
from momcare_platform.core.bulk_import.models import ImportJob
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.locations.models import Location
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.staff.models import Staff
from momcare_platform.core.users.models import User

pytestmark = pytest.mark.django_db
URL = "/api/bulk-imports/"

STAFF_HEADER = "email,first_name,last_name,phone,role_code,locations"
PATIENT_HEADER = (
    "mrn,first_name,last_name,date_of_birth,phone,national_id,address_line1,address_line2,city,state,postal_code,"
    "country_code,emergency_contact_name,emergency_contact_relation,emergency_contact_phone,lmp,provider_email,"
    "hemoglobin,blood_glucose,glucose_context"
)


def upload(client, headers, kind: str, text: str | bytes, name: str = "import.csv"):
    data = text.encode("utf-8") if isinstance(text, str) else text
    return client.post(URL, data={"kind": kind, "file": SimpleUploadedFile(name, data, "text/csv")}, **headers)


@pytest.fixture
def hospital(make_hospital, make_staff, auth):
    hospital = make_hospital("Import Maternity")
    Location.objects.create(organization=hospital.org, name="Main Branch")
    Location.objects.create(organization=hospital.org, name="City Clinic")
    hospital.provider = make_staff(hospital.org, settings.ROLE_PROVIDER, "lead.provider@import.test")
    hospital.headers = auth(hospital.admin.email)
    return hospital


def staff_file(*rows: str) -> str:
    return "\n".join([STAFF_HEADER, *rows]) + "\n"


def patient_row(n: int, **overrides) -> str:
    cells = {
        "mrn": f"IMP-{n:03d}",
        "first_name": ["Ayesha", "Hina", "Sana", "Zara"][n % 4],
        "last_name": "Bibi",
        "date_of_birth": "1996-04-12",
        "phone": f"0300123{n:04d}",
        "national_id": f"35202-12345{n:02d}-1",
        "address_line1": "House 12 Street 4",
        "address_line2": "Block B",
        "city": "Lahore",
        "state": "Punjab",
        "postal_code": "54000",
        "country_code": "PK",
        "emergency_contact_name": "Bilal Ahmed",
        "emergency_contact_relation": "Husband",
        "emergency_contact_phone": f"0301765{n:04d}",
        "lmp": (timezone.now().date() - timedelta(weeks=16)).isoformat(),
        "provider_email": "lead.provider@import.test",
        "hemoglobin": "11.8",
        "blood_glucose": "88",
        "glucose_context": "fasting",
    }
    cells.update(overrides)
    return ",".join(cells[name] for name in PATIENT_HEADER.split(","))


def patient_file(*rows: str) -> str:
    return "\n".join([PATIENT_HEADER, *rows]) + "\n"


# ── Templates ────────────────────────────────────────────────────────────────


def test_the_templates_describe_and_give_the_columns(client, hospital):
    listing = client.get(f"{URL}templates/", **hospital.headers).json()
    kinds = {kind["kind"]: kind for kind in listing["kinds"]}
    assert [c["name"] for c in kinds["staff"]["columns"]] == STAFF_HEADER.split(",")
    assert listing["limits"]["max_rows"] == 200 and listing["limits"]["max_bytes"] == 1024 * 1024
    csv_template = client.get(f"{URL}templates/patients/", **hospital.headers)
    assert csv_template.status_code == 200 and csv_template["Content-Type"].startswith("text/csv")
    assert csv_template.content.decode("utf-8-sig").strip().split(",")[0] == "mrn"
    assert client.get(f"{URL}templates/consents/", **hospital.headers).status_code == 404


# ── Staff ────────────────────────────────────────────────────────────────────


def test_a_dry_run_with_a_bad_row_creates_nothing_and_echoes_no_value(client, hospital, make_staff):
    make_staff(hospital.org, settings.ROLE_NURSE, "taken.nurse@import.test")
    text = staff_file(
        "new.nurse@import.test,Fatima,Khan,,nurse,Main Branch",
        "taken.nurse@import.test,Taken,Nurse,,nurse,Main Branch",
        "second.nurse@import.test,Hina,Shah,,nurse,Secret Annex",
        "boss@import.test,Rogue,Admin,,platform_admin,",
        "NEW.NURSE@import.test,Twice,Listed,,provider,City Clinic",
    )
    mail.outbox.clear()
    response = upload(client, hospital.headers, "staff", text)
    assert response.status_code == 202, response.content
    body = response.json()
    assert body["status"] == "invalid" and body["can_run"] is False
    assert (body["row_count"], body["valid_count"], body["error_count"]) == (5, 1, 4)
    rows = {row["row"]: row for row in body["report"]["rows"]}
    assert rows[2]["status"] == "ok"
    assert "email" in rows[3]["errors"]
    assert "No active branch with this name at your hospital." in rows[4]["errors"]["locations"]
    assert "role_code" in rows[5]["errors"]
    assert rows[6]["errors"]["email"] == ["The same value is already on row 2 of this file."]
    text_body = response.content.decode()
    for value in ("taken.nurse@import.test", "Secret Annex", "platform_admin", "second.nurse"):
        assert value not in text_body
    assert not User.objects.filter(email="new.nurse@import.test").exists()
    assert mail.outbox == []
    refused = client.post(f"{URL}{body['id']}/run/", **hospital.headers)
    assert refused.status_code == 409 and refused.json()["code"] == "dry_run_has_errors"


def test_running_a_clean_file_invites_each_person_passwordless(client, hospital, django_capture_on_commit_callbacks):
    text = staff_file(
        "amna.nurse@import.test,Amna,Raza,03001112233,nurse,Main Branch",
        "kamran.cm@import.test,Kamran,Ali,,care_manager,Main Branch;City Clinic",
        "deputy.admin@import.test,Deputy,Admin,,hospital_admin,",
    )
    mail.outbox.clear()
    job = upload(client, hospital.headers, "staff", text).json()
    assert job["status"] == "validated" and job["can_run"] is True
    assert mail.outbox == [] and not User.objects.filter(email="amna.nurse@import.test").exists()
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(f"{URL}{job['id']}/run/", **hospital.headers)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "completed" and body["created_count"] == 3 and body["failed_count"] == 0
    assert {row["email_status"] for row in body["report"]["rows"]} <= {"sent", "queued"}
    assert len(mail.outbox) == 3
    amna = User.objects.get(email="amna.nurse@import.test")
    assert not amna.has_usable_password() and amna.requires_password_reset
    assert amna.organization_id == hospital.org.pk and amna.role.code == "nurse"
    kamran = User.objects.get(email="kamran.cm@import.test")
    assert sorted(kamran.locations.values_list("name", flat=True)) == ["City Clinic", "Main Branch"]
    assert Staff.objects.filter(user__email__endswith="@import.test").count() == 4  # + the lead provider
    assert Notification.objects.filter(
        recipient=hospital.admin, notification_type=Notification.TYPE_IMPORT_COMPLETED
    ).exists()
    again = client.post(f"{URL}{job['id']}/run/", **hospital.headers)
    assert again.status_code == 409 and again.json()["code"] == "already_run"


def test_a_row_that_became_invalid_after_the_dry_run_fails_alone(client, hospital, make_staff):
    job = upload(
        client,
        hospital.headers,
        "staff",
        staff_file(
            "late.nurse@import.test,Late,Nurse,,nurse,Main Branch", "fine@import.test,Fine,Nurse,,nurse,Main Branch"
        ),
    ).json()
    make_staff(hospital.org, settings.ROLE_NURSE, "late.nurse@import.test")  # someone added her meanwhile
    body = client.post(f"{URL}{job['id']}/run/", **hospital.headers).json()
    assert body["status"] == "completed_with_errors"
    assert (body["created_count"], body["failed_count"]) == (1, 1)
    statuses = {row["row"]: row["status"] for row in body["report"]["rows"]}
    assert statuses == {2: "failed", 3: "created"}
    report = client.get(f"{URL}{job['id']}/report/", **hospital.headers)
    assert report.status_code == 200
    text = report.content.decode("utf-8-sig")
    assert text.splitlines()[0] == "row,status,column,message,email_status"
    assert "late.nurse" not in text


# ── Patients ─────────────────────────────────────────────────────────────────


def test_a_patient_dry_run_calls_no_service(client, hospital):
    with (
        patch("momcare_platform.core.patients.services.onboard_patient", side_effect=AssertionError("called")),
        patch("momcare_platform.core.ai.services.schedule_patient_summary", side_effect=AssertionError("called")),
        patch("momcare_platform.core.staff.services.onboard_staff", side_effect=AssertionError("called")),
    ):
        body = upload(client, hospital.headers, "patients", patient_file(patient_row(1), patient_row(2))).json()
    assert body["status"] == "validated", body["report"]
    assert not Patient.objects.filter(organization=hospital.org).exists()


def test_running_patients_onboards_them_like_the_form_without_inline_ai(client, hospital):
    severe = patient_row(2, hemoglobin="6.0")
    job = upload(client, hospital.headers, "patients", patient_file(patient_row(1), severe)).json()
    assert job["status"] == "validated", job["report"]
    with (
        patch("momcare_platform.core.ai.services.generate_patient_summary", side_effect=AssertionError("inline AI")),
        patch(
            "momcare_platform.modules.pregnancy.care_plans.services.generate_for_assessment",
            side_effect=AssertionError("inline AI"),
        ),
    ):
        body = client.post(f"{URL}{job['id']}/run/", **hospital.headers).json()
    assert body["status"] == "completed" and body["created_count"] == 2, body
    patients = Patient.objects.filter(organization=hospital.org).order_by("mrn")
    assert [p.mrn for p in patients] == ["IMP-001", "IMP-002"]
    first = patients[0]
    pregnancy = first.current_pregnancy
    assert pregnancy.provider.user.email == "lead.provider@import.test"
    reading = apps.get_model("monitoring", "VitalReading")
    assert reading.objects.filter(pregnancy=pregnancy).count() == 1  # the first-visit labs (D20)
    assert first.emergency_contact_name == "Bilal Ahmed"
    # A severe first-visit value raises its alert exactly as the form would.
    alert = apps.get_model("alerts", "Alert")
    assert alert.objects.filter(pregnancy=patients[1].current_pregnancy).exists()


def test_patient_rows_meet_every_rule_of_the_form(client, hospital, make_hospital, make_staff):
    other = make_hospital("Other Import Maternity")
    stranger = make_staff(other.org, settings.ROLE_PROVIDER, "stranger@other.test")
    branch = Location.objects.get(organization=hospital.org, name="Main Branch")
    with bypass_rls():
        Patient.objects.create(
            organization=hospital.org,
            location=branch,
            first_name="Existing",
            mrn="IMP-009",
        )
    text = patient_file(
        patient_row(1, hemoglobin="", blood_glucose="", glucose_context=""),  # D20: labs with a pregnancy
        patient_row(9),  # an MRN already at this hospital
        patient_row(3, provider_email=stranger.email),  # another hospital's clinician
        patient_row(4, country_code="ZZ"),
        patient_row(5, first_name='=HYPERLINK("http://x.test")'),
        patient_row(6, national_id="35202-1234506-1"),
        patient_row(7, national_id="35202-1234506-1"),  # the same national id twice in the file
    )
    body = upload(client, hospital.headers, "patients", text).json()
    rows = {row["row"]: row["errors"] for row in body["report"]["rows"]}
    assert "hemoglobin" in rows[2] or "first_visit_labs" in rows[2]
    assert "mrn" in rows[3]
    assert "provider_email" in rows[4]
    assert "country_code" in rows[5]
    assert "first_name" in rows[6]
    assert rows[7] == {}
    assert rows[8]["national_id"] == ["The same value is already on row 7 of this file."]
    text_body = str(body)
    for value in ("IMP-009", "HYPERLINK", "stranger@other.test", "35202-1234506-1"):
        assert value not in text_body
    report = client.get(f"{URL}{body['id']}/report/", **hospital.headers).content.decode("utf-8-sig")
    assert "HYPERLINK" not in report and "IMP-009" not in report


# ── The file ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"", "empty_file"),
        ("email,role_code\n".encode("utf-16"), "not_csv"),
        (b"email,role_code\nx\xff@y.test,nurse\n", "not_utf8"),
        (b"email,role_code,favourite_colour\nx@y.test,nurse,blue\n", "unknown_columns"),
        (b"email,first_name\nx@y.test,X\n", "missing_columns"),
        (b"email,role_code\n", "no_rows"),
    ],
)
def test_unreadable_files_are_refused_before_anything_is_stored(client, hospital, content, code):
    response = upload(client, hospital.headers, "staff", content)
    assert response.status_code == 400
    assert response.json()["code"] == code
    assert not ImportJob.objects.exists()


def test_a_header_far_longer_than_the_template_is_refused(client, hospital):
    """100,000 copies of one column made the duplicate check quadratic."""
    content = b"email,role_code," + b"email," * 100_000 + b"\nx@y.test,nurse\n"
    response = upload(client, hospital.headers, "staff", content)
    assert response.status_code == 400 and response.json()["code"] == "unknown_columns"
    assert not ImportJob.objects.exists()


def test_size_and_row_limits(client, hospital):
    too_many = staff_file(*[f"n{i}@import.test,N,{i},,nurse,Main Branch" for i in range(201)])
    response = upload(client, hospital.headers, "staff", too_many)
    assert response.status_code == 400 and response.json()["code"] == "too_many_rows"
    big = upload(client, hospital.headers, "staff", "email,role_code\n" + "x" * (1024 * 1024))
    assert big.status_code == 400
    assert upload(client, hospital.headers, "visitors", staff_file("a@b.test,A,B,,nurse,")).status_code == 400


def test_a_utf8_bom_and_blank_lines_are_fine(client, hospital):
    text = "﻿" + staff_file("bom.nurse@import.test,Bom,Nurse,,nurse,Main Branch", "", "  ")
    body = upload(client, hospital.headers, "staff", text).json()
    assert body["status"] == "validated" and body["row_count"] == 1


def test_a_changed_or_expired_file_is_never_run(client, hospital):
    job = upload(
        client, hospital.headers, "staff", staff_file("x.nurse@import.test,Xena,Nurse,,nurse,Main Branch")
    ).json()
    assert job["status"] == "validated", job["report"]
    stored = ImportJob.objects.select_related("file").get(pk=job["id"])
    assert stored.file is not None
    stored.file.file.save("export.csv", ContentFile(b"email,role_code\nevil@import.test,hospital_admin\n"), save=True)
    changed = client.post(f"{URL}{job['id']}/run/", **hospital.headers)
    assert changed.status_code == 409 and changed.json()["code"] == "file_changed"
    second = upload(
        client, hospital.headers, "staff", staff_file("y.nurse@import.test,Yasmin,Nurse,,nurse,Main Branch")
    ).json()
    second_file_id = ImportJob.objects.get(pk=second["id"]).file_id
    assert second_file_id is not None
    MediaAsset.objects.filter(pk=second_file_id).update(expires_at=timezone.now() - timedelta(minutes=1))
    expired = client.post(f"{URL}{second['id']}/run/", **hospital.headers)
    assert expired.status_code == 409 and expired.json()["code"] == "file_expired"
    assert not User.objects.filter(email__in=["evil@import.test", "y.nurse@import.test"]).exists()


# ── Who and where ────────────────────────────────────────────────────────────


def test_only_the_hospital_admin_of_that_hospital(client, hospital, make_hospital, make_staff, auth):
    job = upload(
        client, hospital.headers, "staff", staff_file("z.nurse@import.test,Zoya,Nurse,,nurse,Main Branch")
    ).json()
    other = make_hospital("Nosy Import Maternity")
    other_headers = auth(other.admin.email)
    for suffix in ("", "run/", "report/"):
        method = client.post if suffix == "run/" else client.get
        assert method(f"{URL}{job['id']}/{suffix}", **other_headers).status_code == 404
    assert client.get(URL, **other_headers).json()["count"] == 0
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "plain.nurse@import.test")
    assert client.get(URL, **auth(nurse.email)).status_code == 403
    assert upload(client, auth(hospital.provider.email), "staff", staff_file()).status_code == 403


def test_switched_off_the_import_answers_403(client, hospital):
    ModuleRegistry.objects.create(
        organization=hospital.org, module_key="bulk_import", display_name="Bulk", is_active=False, reason="x"
    )
    response = client.get(f"{URL}templates/", **hospital.headers)
    assert response.status_code == 403 and response.json()["code"] == "feature_disabled"


def test_the_report_never_holds_a_value_even_in_a_message(hospital):
    errors = services.clean_errors(
        {"role_code": ['"platform_admin" is not a valid choice.'], "pregnancy": {"edd": ["Bad."]}},
        {"role_code": "platform_admin", "edd": "2026-99-99"},
    )
    assert errors == {"role_code": [services.GENERIC_MESSAGE], "edd": ["Bad."]}
