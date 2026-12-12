"""Phase 1: private files behind signed links, PHI kept out of request logs,
audit rows for every PHI route, and bypass_rls() no longer leaking."""

from __future__ import annotations

import json
import logging
from unittest.mock import patch

import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.test import Client

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.storage import DatabaseStorage, sign_file_name
from momcare_platform.core.organization.models import AuditLog
from momcare_platform.core.staff.models import Staff

pytestmark = pytest.mark.django_db


# ── Private files ────────────────────────────────────────────────────────────


def _saved():
    return DatabaseStorage().save(
        "staff/2026/12/photo.jpg", SimpleUploadedFile("p.jpg", b"jpeg", content_type="image/jpeg")
    )


def test_a_file_without_a_link_is_401():
    name = _saved()
    assert Client().get(f"/media/db/{name}").status_code == 401


def test_a_forged_or_borrowed_token_is_404():
    name = _saved()
    other = DatabaseStorage().save("staff/2026/12/other.jpg", ContentFile(b"x"))
    assert Client().get(f"/media/db/{name}?token=forged").status_code == 404
    assert Client().get(f"/media/db/{name}?token={sign_file_name(other)}").status_code == 404


def test_an_expired_link_is_404(settings):
    name = _saved()
    url = DatabaseStorage().url(name)
    import time  # noqa: PLC0415

    later = time.time() + settings.SIGNED_FILE_URL_MAX_AGE + 5
    with patch("django.core.signing.time.time", return_value=later):
        assert Client().get(url).status_code == 404


def test_a_valid_link_serves_the_file_privately_and_sandboxed():
    name = _saved()
    response = Client().get(DatabaseStorage().url(name))
    assert response.status_code == 200
    assert response.content == b"jpeg"
    assert "private" in response["Cache-Control"]
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Content-Security-Policy"].startswith("sandbox")


def test_a_staff_photo_in_the_api_comes_with_a_working_signed_link(client, make_hospital, auth):
    hospital = make_hospital("Photo Hospital")
    staff = Staff.objects.create(user=hospital.admin, employee_id="PHO-0001")
    staff.photo.save("me.jpg", SimpleUploadedFile("me.jpg", b"face", content_type="image/jpeg"))

    url = client.get(f"/api/staff/{staff.id}/", **auth(hospital.admin.email)).json()["photo"]

    assert "token=" in url
    path = url.split("testserver", 1)[-1] if "testserver" in url else url
    assert Client().get(path).content == b"face"


# ── PHI out of logs ──────────────────────────────────────────────────────────


def test_request_logs_print_the_path_without_the_query_string(client, make_hospital, auth, caplog):
    hospital = make_hospital("Log Hospital")
    headers = auth(hospital.admin.email)
    with caplog.at_level(logging.INFO, logger="momcare_platform.core.common.middleware"):
        client.get("/api/patients/?search=Ayesha%20Bibi", **headers)

    lines = [r for r in caplog.records if r.name == "momcare_platform.core.common.middleware"]
    assert lines
    for record in lines:
        assert "Ayesha" not in record.getMessage()
        assert "search" not in str(getattr(record, "path", ""))


def test_sentry_events_lose_the_query_string():
    from momcare_platform.core.common.request_logging import scrub_sentry_event  # noqa: PLC0415

    event = {"request": {"url": "https://api/x/?search=Ayesha", "query_string": "search=Ayesha", "data": {"a": 1}}}
    scrubbed = scrub_sentry_event(event, None)
    assert scrubbed["request"] == {"url": "https://api/x/"}


# ── Audit coverage ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        "/api/care-plans/",
        "/api/patient-requests/",
        "/api/risk/bulk-review/",
        "/api/devices/",
        "/api/care-plan-preferences/",
    ],
)
def test_phase1_phi_routes_are_audited(client, make_hospital, auth, path):
    hospital = make_hospital("Audit Hospital")
    headers = auth(hospital.admin.email)
    client.get(path, **headers)

    with bypass_rls():
        row = AuditLog.objects.filter(endpoint=path).first()
    assert row is not None, f"no audit row for {path}"
    assert row.user_id == hospital.admin.id


def test_a_patients_own_profile_reads_are_audited(client):
    from django.core import mail  # noqa: PLC0415

    from momcare_platform.core.patients.tests.conftest import REGISTER, VERIFY_EMAIL, code_from_email  # noqa: PLC0415

    body = {
        "email": "her@example.test",
        "password": "HerOwnPick!2026",
        "first_name": "Ayesha",
        "last_name": "Bibi",
        "address_line1": "House 1",
        "address_line2": "Street 2",
        "city": "Lahore",
        "state": "Punjab",
        "postal_code": "54000",
        "country": "Pakistan",
    }
    assert client.post(REGISTER, data=json.dumps(body), content_type="application/json").status_code == 201
    token = client.post(
        VERIFY_EMAIL,
        data=json.dumps({"email": body["email"], "code": code_from_email(mail.outbox[-1])}),
        content_type="application/json",
    ).json()["access"]

    client.get("/api/my-profile/", HTTP_AUTHORIZATION=f"Bearer {token}")

    with bypass_rls():
        assert AuditLog.objects.filter(endpoint="/api/my-profile/", user__email=body["email"]).exists()


# ── bypass_rls() ends where its block ends ───────────────────────────────────


def _bypass_setting():
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('app.rls_bypass', true)")
        return cursor.fetchone()[0]


def test_bypass_does_not_outlive_its_block_inside_a_transaction():
    """SET LOCAL survives a released savepoint: before Phase 1 a bypass opened
    for one uniqueness check stayed on for the rest of the request."""
    with transaction.atomic():
        with bypass_rls():
            assert _bypass_setting() == "on"
        assert _bypass_setting() in ("", None, "off")


def test_a_nested_bypass_keeps_its_parent_on():
    with transaction.atomic():
        with bypass_rls():
            with bypass_rls():
                pass
            assert _bypass_setting() == "on"
        assert _bypass_setting() in ("", None, "off")


def test_a_forged_forwarded_address_never_loses_the_audit_row(client, make_hospital, auth):
    """X-Forwarded-For: junk was written as the audit row's inet address: the
    insert failed and the PHI read went unrecorded (12 Dec 2026)."""
    hospital = make_hospital("Forged Address Hospital")
    headers = auth(hospital.admin.email)
    client.get("/api/care-plans/", HTTP_X_FORWARDED_FOR="junk", **headers)

    with bypass_rls():
        row = AuditLog.objects.filter(endpoint="/api/care-plans/").first()
    assert row is not None and row.user_id == hospital.admin.id
    assert row.ip_address != "junk"  # the forged header is not trusted past NUM_PROXIES
