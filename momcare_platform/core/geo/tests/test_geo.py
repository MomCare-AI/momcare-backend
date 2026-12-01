"""Structured addresses (D23): the reference tables, the picker endpoints, the
loader, and the address rules on a write endpoint."""

from __future__ import annotations

import json

import pytest
from django.core.management import call_command

from momcare_platform.conftest import with_onboarding_defaults
from momcare_platform.core.common.countries import country_code_for, country_name
from momcare_platform.core.geo import loaders
from momcare_platform.core.geo.models import AdminArea, Country
from momcare_platform.core.organization.models import Organization

pytestmark = pytest.mark.django_db

ADDRESS = {
    "address_line1": "House 12, Street 4",
    "address_line2": "F-7",
    "city": "Lahore",
    "state": "",
    "postal_code": "54000",
}


def test_every_iso_country_is_seeded_with_short_display_names():
    assert Country.objects.count() == 249
    assert Country.objects.get(code="PK").name == "Pakistan"
    assert Country.objects.get(code="IR").name == "Iran", "the form's short name, not the ISO long form"


def test_pakistan_has_provinces_and_a_few_districts():
    punjab = AdminArea.objects.get(code="PK-PB")
    assert punjab.level == 1 and punjab.name == "Punjab"
    assert AdminArea.objects.filter(parent=punjab, level=2, name="Lahore").exists()


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Pakistan", "PK"),
        ("pakistan ", "PK"),
        ("PK", "PK"),
        ("pk", "PK"),
        ("Congo (DRC)", "CD"),
        ("Turkey", "TR"),
        ("South Korea", "KR"),
        ("Narnia", None),
        ("", None),
        ("XX", None),
        ("Paki", None),
        ("PAK", "PK"),
    ],
)
def test_country_resolution_is_exact(text, code):
    assert country_code_for(text) == code


def test_meta_countries_and_search(client):
    body = client.get("/api/meta/countries/?search=pak").json()
    assert [row["code"] for row in body["results"]] == ["PK"]
    assert body["results"][0]["has_admin_areas"] is True
    assert client.get("/api/meta/countries/").json()["count"] == 249


def test_meta_admin_areas(client):
    provinces = client.get("/api/meta/admin-areas/?country=pk&level=1").json()
    names = {row["name"] for row in provinces["results"]}
    assert {"Punjab", "Sindh", "Balochistan", "Khyber Pakhtunkhwa"} <= names
    assert "GeoNames" in provinces["attribution"]

    punjab = AdminArea.objects.get(code="PK-PB")
    districts = client.get(f"/api/meta/admin-areas/?country=PK&level=2&parent={punjab.id}&search=lah").json()
    assert [row["name"] for row in districts["results"]] == ["Lahore"]


@pytest.mark.parametrize("query", ["", "?country=PK&level=3", "?country=PK&parent=abc"])
def test_meta_admin_areas_rejects_bad_queries(client, query):
    assert client.get(f"/api/meta/admin-areas/{query}").status_code == 400


def test_meta_validation_rules_is_public(client):
    body = client.get("/api/meta/validation-rules/").json()
    assert body["vitals"]["heart_rate"]["max"] == 250
    assert body["password"]["min_length"] == 8


def test_geonames_loader_links_matching_provinces_and_adds_districts(tmp_path):
    admin1 = tmp_path / "admin1.txt"
    admin1.write_text("PK.04\tPunjab\tPunjab\t1167710\nPK.99\tTest Territory\tTest Territory\t1\n", encoding="utf-8")
    admin2 = tmp_path / "admin2.txt"
    admin2.write_text("PK.04.1234\tKasur District\tKasur District\t2\n", encoding="utf-8")

    call_command("load_admin_areas", geonames_admin1=str(admin1), geonames_admin2=str(admin2))
    call_command("load_admin_areas", geonames_admin1=str(admin1), geonames_admin2=str(admin2))  # idempotent

    punjab = AdminArea.objects.get(code="PK-PB")
    assert punjab.geonames_code == "PK.04", "matched by name, not duplicated"
    assert AdminArea.objects.filter(country_id="PK", level=1, name="Punjab").count() == 1
    assert AdminArea.objects.filter(code="PK.99", level=1).count() == 1
    kasur = AdminArea.objects.get(code="PK.04.1234")
    assert kasur.parent == punjab and kasur.level == 2


def test_backfill_reports_unmatched_countries(make_hospital):
    hospital = make_hospital("Backfill Hospital")
    Organization.objects.filter(pk=hospital.org.pk).update(country="Atlantis", country_code="")
    Organization.objects.filter(pk=hospital.org.pk).update(country="pakistan", country_code="")
    other = make_hospital("Backfill Two")
    Organization.objects.filter(pk=other.org.pk).update(country="Atlantis", country_code="")

    unmatched = loaders.backfill_country_codes([Organization])

    assert unmatched == {"organization.Organization": ["Atlantis"]}
    hospital.org.refresh_from_db()
    assert (hospital.org.country_code, hospital.org.country) == ("PK", "Pakistan")


def test_orm_writes_keep_code_and_name_in_step(make_hospital):
    org = make_hospital("Step Hospital").org
    assert org.country_code == "PK"
    org.country_code = "NG"
    org.save()
    org.refresh_from_db()
    assert org.country == country_name("NG") == "Nigeria"
    assert org.region == "africa"


# ── On a write endpoint ──────────────────────────────────────────────────────


def _post(client, headers, **body):
    return client.post(
        "/api/patients/",
        data=json.dumps(with_onboarding_defaults({"first_name": "Ayesha", **ADDRESS, **body})),
        content_type="application/json",
        **headers,
    )


def test_patient_onboarding_takes_a_code_and_areas(client, make_hospital, auth):
    hospital = make_hospital("Structured Hospital")
    punjab = AdminArea.objects.get(code="PK-PB")
    lahore = AdminArea.objects.get(parent=punjab, name="Lahore")

    response = _post(client, auth(hospital.admin.email), country_code="pk", admin1=punjab.id, admin2=lahore.id)

    assert response.status_code == 201, response.content
    detail = client.get(f"/api/patients/{response.json()['id']}/", **auth(hospital.admin.email)).json()
    assert (detail["country_code"], detail["country"], detail["admin1"], detail["admin2"]) == (
        "PK",
        "Pakistan",
        punjab.id,
        lahore.id,
    )
    assert detail["state"] == "Punjab", "a blank state is filled from the province"


def test_a_district_must_belong_to_the_province_and_country(client, make_hospital, auth):
    hospital = make_hospital("Mismatch Hospital")
    headers = auth(hospital.admin.email)
    punjab = AdminArea.objects.get(code="PK-PB")
    karachi = AdminArea.objects.get(name="Karachi Central")
    kenya_area = AdminArea.objects.filter(country_id="KE", level=1).first()
    assert kenya_area is not None

    wrong_parent = _post(client, headers, country_code="PK", admin1=punjab.id, admin2=karachi.id)
    wrong_country = _post(client, headers, country_code="PK", admin1=kenya_area.id)
    level_swapped = _post(client, headers, country_code="PK", admin1=karachi.id)

    assert wrong_parent.status_code == 400 and "admin2" in wrong_parent.json()
    assert wrong_country.status_code == 400 and "admin1" in wrong_country.json()
    assert level_swapped.status_code == 400 and "admin1" in level_swapped.json()


def test_unknown_country_code_is_refused(client, make_hospital, auth):
    hospital = make_hospital("Bad Code Hospital")
    response = _post(client, auth(hospital.admin.email), country_code="XX")
    assert response.status_code == 400 and "country_code" in response.json()
