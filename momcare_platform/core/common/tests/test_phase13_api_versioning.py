"""Phase 13: the /api/v1/ alias and an OpenAPI schema that generates cleanly."""

from __future__ import annotations

import pytest
from django.core.management import call_command
from django.urls import reverse

from momcare_platform.core.users.models import User


def test_the_schema_generates_with_zero_warnings(tmp_path):
    """``spectacular --validate --fail-on-warn`` raises on any warning or error
    (before Phase 13 it crashed outright on a view attribute named ``action``)."""
    out = tmp_path / "schema.yml"
    call_command("spectacular", "--validate", "--fail-on-warn", "--file", str(out))
    text = out.read_text()
    assert "/api/my-data-export/:" in text
    assert "/api/account-closures/{closure_id}/complete/:" in text
    assert "/api/v1/" not in text  # the alias is documented once, as /api/
    # A view without its own docstring is not described by the scoping mixin.
    assert "Filter a viewset queryset to the requesting user's hospital" not in text


@pytest.mark.django_db
def test_swagger_schema_is_served_to_an_admin(client):
    admin = User.objects.create_superuser(email="schema-admin@momcare.test", password="TestPass!2026")
    client.force_login(admin)
    response = client.get("/api/schema/?format=json")
    assert response.status_code == 200
    assert "/api/patients/" in response.json()["paths"]
    assert client.get("/api/docs/").status_code == 200


def test_reverse_keeps_the_unversioned_prefix():
    assert reverse("api:my-data-export") == "/api/my-data-export"
    assert reverse("api-v1:my-data-export") == "/api/v1/my-data-export"


@pytest.mark.django_db
def test_both_prefixes_serve_the_same_view(client, make_hospital, auth):
    hospital = make_hospital("Versioned Hospital")
    headers = auth(hospital.admin.email)
    plain = client.get("/api/patients/", **headers)
    versioned = client.get("/api/v1/patients/", **headers)
    assert plain.status_code == versioned.status_code == 200
    assert plain.json()["count"] == versioned.json()["count"]
    # Login works under the alias too (mobile token mode).
    login = client.post(
        "/api/v1/auth/login/",
        data={"email": hospital.admin.email, "password": hospital.password},
        content_type="application/json",
        HTTP_X_CLIENT_TYPE="mobile",
    )
    assert login.status_code == 200 and "refresh" in login.json()
