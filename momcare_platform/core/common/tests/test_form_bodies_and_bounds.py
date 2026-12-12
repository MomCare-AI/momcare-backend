"""Review fixes, 12 Dec 2026 (night): form/multipart bodies get the JSON
parser's NUL rule, and a handful of public or staff inputs that were 500s."""

import json

import pytest

from momcare_platform.core.ngo.tests.fixtures import application_form

pytestmark = pytest.mark.django_db

PASSWORD = "HerOwnPick!2026"


@pytest.mark.parametrize(
    "url",
    ["/api/auth/login/", "/api/auth/patient/verify-email/", "/api/auth/patient/resend-verification/"],
)
def test_a_nul_in_a_form_body_is_a_400(client, url):
    response = client.post(
        url, data="email=a%00b%40x.test&password=x&code=123456", content_type="application/x-www-form-urlencoded"
    )
    assert response.status_code == 400, response.content


def test_a_nul_in_a_multipart_field_is_a_400(client):
    response = client.post("/api/auth/login/", data={"email": "a\x00b@x.test", "password": "x"})
    assert response.status_code == 400, response.content


def test_sign_up_with_a_number_as_email_and_a_phone_is_a_400(client):
    body = {
        "email": 123,
        "phone": "03001234567",
        "password": PASSWORD,
        "first_name": "Ayesha",
        "last_name": "Bibi",
        "address_line1": "House 12",
        "city": "Islamabad",
        "country": "Pakistan",
    }
    response = client.post("/api/auth/patient/register/", data=json.dumps(body), content_type="application/json")
    assert response.status_code == 400, response.content


def test_an_admin_area_parent_of_superscript_digits_is_a_400(client):
    response = client.get("/api/meta/admin-areas/?country=PK&level=2&parent=%C2%B2")
    assert response.status_code == 400, response.content


def test_a_deeply_nested_service_areas_value_is_a_400(client):
    response = client.post("/api/ngo-applications/", data=application_form(service_areas="[" * 100_000))
    assert response.status_code == 400, response.content
    assert "service_areas" in response.json()


def test_an_app_version_with_superscript_digits_is_not_a_version():
    """ "²".isdigit() is True and int("²") raises: X-App-Version: 1.² was a 500."""
    from momcare_platform.core.users.api.app_views import parse_version  # noqa: PLC0415

    assert parse_version("1.²") is None
    assert parse_version("1.4.2") == (1, 4, 2)
