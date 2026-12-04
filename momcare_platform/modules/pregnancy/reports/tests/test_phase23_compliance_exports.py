"""Phase 23 (design A8): the hospital's access log and consent report through
the export pipeline -- administrators only, scoped to their own hospital,
formula-safe CSV behind a signed link."""

from __future__ import annotations

import csv
import io

import pytest

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.organization.models import AuditLog
from momcare_platform.core.patients.consents import record_consent
from momcare_platform.modules.pregnancy.reports.models import ReportExport
from momcare_platform.modules.pregnancy.reports.tests.conftest import post

pytestmark = pytest.mark.django_db
URL = "/api/reports/exports/"


def download(client, body) -> list[list[str]]:
    response = client.get(body["download"]["url"].replace("http://testserver", ""))
    assert response.status_code == 200
    return list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode("utf-8-sig"))))


@pytest.mark.parametrize("report", ["audit_log", "consent_report"])
def test_compliance_exports_are_the_hospital_admins_only(client, hospital, report):
    for who in ("manager_auth", "provider_auth", "nurse_auth", "care_manager_auth"):
        response = post(client, URL, getattr(hospital, who), {"report": report, "format": "csv"})
        assert response.status_code == 403 and response.json()["code"] == "admin_only"
    assert not ReportExport.objects.filter(report=report).exists()


def test_the_access_log_export_holds_only_this_hospitals_rows(client, hospital):
    # Reading a patient writes an access row for this hospital's provider; the
    # other hospital's provider reads theirs.
    assert client.get(f"/api/patients/{hospital.first.pk}/", **hospital.provider_auth).status_code == 200
    assert client.get(f"/api/patients/{hospital.far.pk}/", **hospital.b_provider_auth).status_code == 200
    with bypass_rls():
        AuditLog.objects.create(
            user=hospital.provider, action="READ", resource="patients", resource_id="x", endpoint='=cmd|"/c calc"!A1'
        )
    body = post(client, URL, hospital.admin_auth, {"report": "audit_log", "format": "csv"}).json()
    assert body["status"] == "ready", body
    rows = download(client, body)
    assert rows[0] == ["Access audit log"]
    header = rows.index(
        ["When (UTC)", "User email", "User role", "Action", "Resource", "Record id", "Endpoint", "IP address"]
    )
    emails = {row[1] for row in rows[header + 1 :]}
    assert "provider@report.test" in emails
    assert "bprovider@elsewhere.test" not in emails
    assert any(row[6].startswith("'=cmd") for row in rows[header + 1 :])


def test_the_access_log_is_csv_for_the_whole_hospital(client, hospital):
    pdf = post(client, URL, hospital.admin_auth, {"report": "audit_log", "format": "pdf"})
    assert pdf.status_code == 400 and "format" in pdf.json()
    narrowed = post(
        client,
        URL,
        hospital.admin_auth,
        {"report": "audit_log", "format": "csv", "filters": {"location": str(hospital.north.pk)}},
    )
    assert narrowed.status_code == 400
    too_long = post(
        client,
        URL,
        hospital.admin_auth,
        {"report": "audit_log", "format": "csv", "filters": {"from": "2024-01-01", "to": "2026-12-01"}},
    )
    assert too_long.status_code == 400


def test_the_consent_report_lists_each_patients_answer_and_never_asked(client, hospital):
    record_consent(
        purpose="document_storage",
        status="granted",
        recorded_by=hospital.a.admin,
        recorded_via="staff",
        patient=hospital.first,
    )
    record_consent(
        purpose="family_alerts",
        status="withdrawn",
        recorded_by=hospital.a.admin,
        recorded_via="staff",
        patient=hospital.second,
    )
    body = post(client, URL, hospital.admin_auth, {"report": "consent_report", "format": "csv"}).json()
    assert body["status"] == "ready" and "from" not in body["filters"]
    rows = download(client, body)
    counts = {row[0]: row[1:] for row in rows if len(row) == 4}
    assert counts["Store her documents"] == ["1", "0", "2"]
    assert counts["Email alerts to her family members"] == ["0", "1", "2"]
    names = [row[1] for row in rows if len(row) > 6]
    assert "Ayesha" in names and "Zara" in names and "Sana" not in names
    ayesha = next(row for row in rows if len(row) > 6 and row[1] == "Ayesha")
    assert any(cell.startswith("granted ") for cell in ayesha) and "never asked" in ayesha
    pdf = post(client, URL, hospital.admin_auth, {"report": "consent_report", "format": "pdf"}).json()
    response = client.get(pdf["download"]["url"].replace("http://testserver", ""))
    assert b"".join(response.streaming_content).startswith(b"%PDF")
