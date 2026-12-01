"""Phase 9: the hospital licence scan -- uploaded at registration or from the
organisation profile, stored privately (Phase 6 media), and viewable by the
platform admin through a short-lived signed link."""

from __future__ import annotations

import pytest
from django.conf import settings

from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.tests.helpers import png_bytes, upload
from momcare_platform.core.organization.models import Organization
from momcare_platform.core.platform_admin.tests.conftest import CONSOLE

pytestmark = pytest.mark.django_db

REGISTRATION = {
    "first_name": "Bilal",
    "last_name": "Ahmed",
    "email": "owner@licensed.test",
    "password": "BrandNewPass!2026",
    "org_name": "Licensed Maternity",
    "license_number": "LIC-0042",
    "org_email": "info@licensed.test",
    "org_phone": "0511111111",
    "address_line1": "22 Blue Area",
    "city": "Islamabad",
    "state": "ICT",
    "postal_code": "44000",
    "country": "Pakistan",
}


def test_registration_can_carry_the_licence_scan(client, root):
    response = client.post(
        "/api/organization/onboard/", data={**REGISTRATION, "license_image": upload(png_bytes(), "licence.png")}
    )
    assert response.status_code == 201, response.content

    org = Organization.objects.get(name="Licensed Maternity")
    assert org.license_document is not None
    assert org.license_document.category == MediaAsset.CATEGORY_HOSPITAL_LICENCE
    assert org.license_document.organization_id == org.pk
    assert org.license_document.patient_id is None

    detail = client.get(f"{CONSOLE}/hospitals/{org.pk}/", **root).json()
    assert detail["license"]["uploaded"] is True
    link = client.get(f"{CONSOLE}/hospitals/{org.pk}/license-image/", **root).json()["link"]
    assert link["mime_type"] == "image/png"
    download = client.get(link["url"].replace("http://testserver", ""))
    assert download.status_code == 200
    assert b"".join(download.streaming_content).startswith(b"\x89PNG")


def test_a_refused_file_refuses_the_whole_application(client):
    response = client.post(
        "/api/organization/onboard/",
        data={**REGISTRATION, "license_image": upload(b"MZ not an image at all", "licence.png")},
    )
    assert response.status_code == 400
    assert "license_image" in response.json()
    assert not Organization.objects.filter(name="Licensed Maternity").exists()


def test_registration_without_a_scan_still_works(client):
    response = client.post("/api/organization/onboard/", data=REGISTRATION, content_type="application/json")
    assert response.status_code == 201
    assert Organization.objects.get(name="Licensed Maternity").license_document is None


def test_hospital_admin_uploads_and_replaces_it_from_the_profile(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Profile Licence")
    headers = auth(hospital.admin.email)

    assert client.get("/api/organization/me/license-image/", **headers).json() == {
        "uploaded": False,
        "uploaded_at": None,
        "link": None,
    }
    first = client.post("/api/organization/me/license-image/", data={"file": upload(png_bytes())}, **headers)
    assert first.status_code == 201, first.content
    assert first.json()["link"]["url"]
    first_asset = Organization.objects.get(pk=hospital.org.pk).license_document
    assert first_asset is not None

    second = client.post(
        "/api/organization/me/license-image/", data={"file": upload(png_bytes(text="renewed"))}, **headers
    )
    assert second.status_code == 201
    hospital.org.refresh_from_db()
    assert hospital.org.license_document_id != first_asset.pk
    first_asset.refresh_from_db()
    assert first_asset.is_deleted is True  # kept as a record, hidden

    profile = client.get("/api/organization/me/", **headers).json()
    assert profile["has_license_image"] is True
    assert profile["license_image_uploaded_at"]

    # Only the hospital admin may change it; any member may view it.
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@profilelicence.test")
    nurse_headers = auth(nurse.email)
    assert (
        client.post("/api/organization/me/license-image/", data={"file": upload(png_bytes())}, **nurse_headers)
    ).status_code == 403
    assert client.get("/api/organization/me/license-image/", **nurse_headers).json()["uploaded"] is True


def test_a_bad_profile_upload_is_400(client, make_hospital, auth):
    hospital = make_hospital("Bad Licence")
    headers = auth(hospital.admin.email)
    response = client.post("/api/organization/me/license-image/", data={"file": upload(b"<svg></svg>")}, **headers)
    assert response.status_code == 400
    assert client.post("/api/organization/me/license-image/", data={}, **headers).status_code == 400


def test_another_hospital_never_sees_the_scan(client, make_hospital, auth):
    """No id in the URL; and the asset itself is under media RLS on its hospital."""
    owner = make_hospital("Scan Owner")
    other = make_hospital("Scan Other")
    client.post("/api/organization/me/license-image/", data={"file": upload(png_bytes())}, **auth(owner.admin.email))
    assert client.get("/api/organization/me/license-image/", **auth(other.admin.email)).json()["uploaded"] is False


def test_licence_is_not_a_patient_document_category(client, make_hospital, auth):
    from momcare_platform.core.media.api.serializers import PatientDocumentUploadSerializer  # noqa: PLC0415

    choices = dict(PatientDocumentUploadSerializer().fields["category"].choices)
    assert MediaAsset.CATEGORY_HOSPITAL_LICENCE not in choices
