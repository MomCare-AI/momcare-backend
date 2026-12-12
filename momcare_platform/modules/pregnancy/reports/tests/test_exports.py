"""POST/GET /api/reports/exports/: built inline (no broker) or by the worker
task, stored privately, a signed link only for the requester, audited,
expiring; the patient list is the hospital admin's only."""

from __future__ import annotations

import csv
import io
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.services import cleanup
from momcare_platform.core.organization.models import AuditLog
from momcare_platform.core.patients.models import Patient
from momcare_platform.modules.pregnancy.reports.exports import safe_cell
from momcare_platform.modules.pregnancy.reports.models import ReportExport
from momcare_platform.modules.pregnancy.reports.tasks import build_export_task
from momcare_platform.modules.pregnancy.reports.tests.conftest import get, post

pytestmark = pytest.mark.django_db
URL = "/api/reports/exports/"


def download(client, export_body) -> bytes:
    url = export_body["download"]["url"]
    response = client.get(url.replace("http://testserver", ""))
    assert response.status_code == 200
    assert response["Content-Disposition"].startswith("attachment;")
    return b"".join(response.streaming_content)


def test_executive_csv_is_built_and_downloadable(client, hospital):
    response = post(client, URL, hospital.admin_auth, {"report": "executive", "format": "csv"})
    assert response.status_code == 202, response.content
    body = response.json()
    assert body["status"] == "ready"  # no broker: built inline
    assert body["download"]["expires_in"] == 300
    assert body["filters"]["from"] and body["filters"]["to"]
    text = download(client, body).decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == ["Executive report"]
    assert ["Section", "Metric", "Value"] in rows
    assert ["risk", "current.high", "2"] in rows
    asset = ReportExport.objects.get(pk=body["id"]).asset
    assert asset is not None
    assert asset.category == MediaAsset.CATEGORY_REPORT_EXPORT
    assert asset.patient_id is None and asset.organization_id == hospital.a.org.pk
    assert asset.expires_at is not None


def test_anc_pdf(client, hospital):
    body = post(client, URL, hospital.admin_auth, {"report": "anc_indicators", "format": "pdf"}).json()
    assert body["status"] == "ready"
    assert download(client, body).startswith(b"%PDF")


def test_patient_list_is_admin_only_and_names_patients(client, hospital):
    for who in ("manager_auth", "provider_auth", "nurse_auth"):
        response = post(client, URL, getattr(hospital, who), {"report": "patient_list", "format": "csv"})
        assert response.status_code == 403
    assert not ReportExport.objects.filter(report="patient_list").exists()
    body = post(client, URL, hospital.admin_auth, {"report": "patient_list", "format": "csv"}).json()
    assert body["status"] == "ready"
    assert body["row_count"] == 3
    text = download(client, body).decode("utf-8-sig")
    assert "Ayesha" in text and "Zara" in text
    assert "Sana" not in text  # hospital B's mother
    pdf = post(client, URL, hospital.admin_auth, {"report": "patient_list", "format": "pdf"}).json()
    assert download(client, pdf).startswith(b"%PDF")


def test_patient_list_cells_cannot_run_as_formulas(client, hospital):
    Patient.objects.filter(pk=hospital.first.pk).update(first_name='=HYPERLINK("http://x.test","a")')
    body = post(client, URL, hospital.admin_auth, {"report": "patient_list", "format": "csv"}).json()
    rows = list(csv.reader(io.StringIO(download(client, body).decode("utf-8-sig"))))
    names = [row[1] for row in rows if len(row) > 2]
    assert '\'=HYPERLINK("http://x.test","a")' in names
    assert all(not name.startswith("=") for name in names)
    assert safe_cell("-3.5") == "-3.5"
    assert safe_cell("@cmd") == "'@cmd"


def test_location_manager_export_is_frozen_to_her_branch(client, hospital):
    body = post(client, URL, hospital.manager_auth, {"report": "executive", "format": "csv", "filters": {}}).json()
    export = ReportExport.objects.get(pk=body["id"])
    assert export.location_ids == [str(hospital.north.pk)]
    rows = list(csv.reader(io.StringIO(download(client, body).decode("utf-8-sig"))))
    assert ["risk", "current.total", "1"] in rows
    other = {"report": "executive", "format": "csv", "filters": {"location": str(hospital.main.pk)}}
    assert post(client, URL, hospital.manager_auth, other).status_code == 404


def test_validation(client, hospital):
    assert post(client, URL, hospital.admin_auth, {"report": "nope", "format": "csv"}).status_code == 400
    assert post(client, URL, hospital.admin_auth, {"report": "executive", "format": "xlsx"}).status_code == 400
    bad = post(client, URL, hospital.admin_auth, {"report": "executive", "format": "csv", "filters": {"from": "x"}})
    assert bad.status_code == 400
    assert "from" in bad.json()["filters"]
    assert post(client, URL, hospital.provider_auth, {"report": "executive", "format": "csv"}).status_code == 403
    assert post(client, URL, hospital.mother_auth, {"report": "executive", "format": "csv"}).status_code == 403


def test_only_the_requester_sees_an_export(client, hospital, make_hospital):
    body = post(client, URL, hospital.admin_auth, {"report": "executive", "format": "csv"}).json()
    detail = f"{URL}{body['id']}/"
    assert get(client, detail, hospital.admin_auth).status_code == 200
    assert get(client, detail, hospital.other_auth).status_code == 404  # another hospital
    assert get(client, detail, hospital.manager_auth).status_code == 404  # a colleague
    assert get(client, URL, hospital.manager_auth).json()["count"] == 0
    assert get(client, URL, hospital.admin_auth).json()["count"] == 1


def test_requests_and_downloads_are_audited(client, hospital):
    body = post(client, URL, hospital.admin_auth, {"report": "patient_list", "format": "csv"}).json()
    download(client, body)
    with bypass_rls():
        rows = AuditLog.objects.filter(user=hospital.a.admin)
        assert rows.filter(resource="reports/exports", action="CREATE").exists()
        asset_id = str(ReportExport.objects.get(pk=body["id"]).asset_id)
        # One row when the link was minted, one when the file was served.
        assert AuditLog.objects.filter(resource="media-asset", resource_id=asset_id).count() == 2


def test_export_expires_with_cleanup(client, hospital):
    body = post(client, URL, hospital.admin_auth, {"report": "executive", "format": "csv"}).json()
    old_url = body["download"]["url"]
    with bypass_rls():
        cleanup(now=timezone.now() + timedelta(hours=25))
    later = get(client, f"{URL}{body['id']}/", hospital.admin_auth).json()
    assert later["status"] == "expired"
    assert later["download"] is None
    assert client.get(old_url.replace("http://testserver", "")).status_code == 404


def test_a_failure_is_reported_not_raised(client, hospital):
    with patch("momcare_platform.modules.pregnancy.reports.exports.build_tables", side_effect=RuntimeError("boom")):
        body = post(client, URL, hospital.admin_auth, {"report": "executive", "format": "csv"}).json()
    assert body["status"] == "failed"
    assert body["error"]
    assert body["download"] is None


def test_worker_task_builds_a_queued_export(client, hospital):
    with bypass_rls():
        export = ReportExport.objects.create(
            organization=hospital.a.org,
            requested_by=hospital.manager,
            report="anc_indicators",
            format="csv",
            filters={"from": None, "to": None},
            location_ids=[str(hospital.north.pk)],
        )
    build_export_task(str(export.pk))  # as the worker would: no request, no tenant
    export.refresh_from_db()
    assert export.status == ReportExport.STATUS_READY
    body = get(client, f"{URL}{export.pk}/", hospital.manager_auth).json()
    assert "Pregnancies at this hospital" in download(client, body).decode("utf-8-sig")


def test_a_demoted_requester_gets_no_link_to_the_patient_list(client, hospital):
    """12 Dec review: the admin-only and branch checks ran only at the request;
    a demoted admin kept minting links to the whole hospital's patient list."""
    from django.conf import settings  # noqa: PLC0415

    from momcare_platform.core.locations.models import Location  # noqa: PLC0415
    from momcare_platform.core.users.models import Role, User  # noqa: PLC0415

    body = post(client, URL, hospital.admin_auth, {"report": "patient_list", "format": "csv"}).json()
    assert body["download"]
    branch = post(client, URL, hospital.manager_auth, {"report": "executive", "format": "csv"}).json()
    assert branch["download"]

    User.objects.filter(pk=hospital.a.admin.pk).update(role=Role.objects.get(code=settings.ROLE_PROVIDER))
    Location.objects.filter(pk=hospital.north.pk).update(location_manager=None)

    again = get(client, f"{URL}{body['id']}/", hospital.admin_auth).json()
    assert again["download"] is None
    assert get(client, f"{URL}{branch['id']}/", hospital.manager_auth).json()["download"] is None


def test_the_worker_does_not_build_for_a_requester_who_lost_the_role(hospital):
    from momcare_platform.modules.pregnancy.reports.exports import run_export  # noqa: PLC0415

    export = ReportExport.objects.create(
        organization_id=hospital.a.org.pk,
        requested_by=hospital.provider,
        report="patient_list",
        format="csv",
        filters={},
        location_ids=None,
        timezone="UTC",
    )
    run_export(export)
    export.refresh_from_db()
    assert export.status == ReportExport.STATUS_FAILED and export.asset is None
