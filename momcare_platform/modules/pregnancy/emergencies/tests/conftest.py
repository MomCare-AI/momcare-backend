"""Shared set-up for the Phase 10B tests: one hospital (and a second, for
isolation), two verified NGOs covering Punjab, a third covering only Sindh, an
ambulance each, a woman enrolled at the hospital and one not enrolled anywhere."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.db import connection

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import (
    MOTHER_PASSWORD,
    PASSWORD,
    district,
    enrol,
    make_app_mother,
    make_coordinator,
    make_ngo,
    punjab,
    sindh,
)
from momcare_platform.modules.pregnancy.emergencies.models import Ambulance


def login(client, email, password=PASSWORD) -> dict:
    response = client.post(
        "/api/auth/login/", data={"email": email, "password": password}, content_type="application/json"
    )
    assert response.status_code == 200, response.content
    return {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}


SOS_BODY = {
    "location_sharing_acknowledged": True,
    "latitude": "31.520400",
    "longitude": "74.358700",
    "accuracy_m": 25,
    "address": "House 12, Street 4, Model Town",
    "callback_phone": "03001234567",
}


@pytest.fixture
def world(make_hospital, make_staff, client):
    lahore = district("Lahore")
    hospital = make_hospital("Mayo Hospital")
    other_hospital = make_hospital("Far Hospital")
    provider = make_staff(hospital.org, settings.ROLE_PROVIDER, "provider@mayo.test")
    other_provider = make_staff(other_hospital.org, settings.ROLE_PROVIDER, "far-provider@far.test")
    one = make_ngo("Edhi Response", band_code="EDH", areas=[(punjab(), None)])
    two = make_ngo("Rescue Aid", band_code="RSA", areas=[(punjab(), lahore)])
    far = make_ngo("Sindh Care", band_code="SND", areas=[(sindh(), None)])
    coordinator = make_coordinator(one.ngo, "coordinator@edhi.test")
    ambulance = Ambulance.objects.create(ngo=one.ngo, registration_number="LEA-1234", vehicle_type="bls", capacity=2)
    other_ambulance = Ambulance.objects.create(ngo=two.ngo, registration_number="LEB-9999")

    enrolled_user = make_app_mother("ayesha@mother.test")
    patient = enrol(enrolled_user, hospital)
    patient.admin1, patient.admin2, patient.country_code = punjab(), lahore, "PK"
    patient.phone = "03111234567"
    patient.save(update_fields=["admin1", "admin2", "country_code", "phone", "updated_at"])
    provider.locations.add(patient.location)
    unenrolled = make_app_mother("sana@mother.test", first_name="Sana")
    unenrolled.admin1, unenrolled.admin2, unenrolled.country_code = punjab(), lahore, "PK"
    unenrolled.save(update_fields=["admin1", "admin2", "country_code", "updated_at"])

    return SimpleNamespace(
        lahore=lahore,
        hospital=hospital,
        other_hospital=other_hospital,
        provider=provider,
        other_provider=other_provider,
        one=one,
        two=two,
        far=far,
        coordinator=coordinator,
        ambulance=ambulance,
        other_ambulance=other_ambulance,
        enrolled_user=enrolled_user,
        patient=patient,
        unenrolled=unenrolled,
        ngo_one=lambda: login(client, one.admin.email),
        ngo_two=lambda: login(client, two.admin.email),
        ngo_far=lambda: login(client, far.admin.email),
        coordinator_auth=lambda: login(client, coordinator.email),
        hospital_admin=lambda: login(client, hospital.admin.email, DEFAULT_PASSWORD),
        provider_auth=lambda: login(client, provider.email, DEFAULT_PASSWORD),
        other_hospital_admin=lambda: login(client, other_hospital.admin.email, DEFAULT_PASSWORD),
        enrolled_auth=lambda: login(client, enrolled_user.email, MOTHER_PASSWORD),
        unenrolled_auth=lambda: login(client, unenrolled.email, MOTHER_PASSWORD),
    )


def sos(client, headers, **overrides):
    return client.post(
        "/api/my-emergency/sos/", data={**SOS_BODY, **overrides}, content_type="application/json", **headers
    )


def post(client, url, headers, body=None):
    return client.post(url, data=body or {}, content_type="application/json", **headers)


# ── Postgres RLS probes (the Phase 10A technique) ───────────────────────────


def probe_role(cursor) -> str:
    """A NOBYPASSRLS role created inside the test's own transaction (CREATE
    ROLE and GRANT roll back with it)."""
    role = f"emerg_probe_{uuid.uuid4().hex[:10]}"
    cursor.execute(f'CREATE ROLE "{role}" NOLOGIN NOBYPASSRLS')
    cursor.execute(f'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{role}"')
    cursor.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
    return role


def count_as(cursor, role, table, *, org=None, ngo=None, where: str = "", params=None) -> int:
    cursor.execute("SAVEPOINT probe")
    try:
        cursor.execute(f'SET LOCAL ROLE "{role}"')
        cursor.execute("SELECT set_config('app.rls_bypass', '', true)")
        cursor.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org) if org else ""])
        cursor.execute("SELECT set_config('app.current_ngo_id', %s, true)", [str(ngo) if ngo else ""])
        cursor.execute(f"SELECT count(*) FROM {table} {where}", params or [])  # noqa: S608 - test tables
        return cursor.fetchone()[0]
    finally:
        cursor.execute("ROLLBACK TO SAVEPOINT probe")


__all__ = ["connection"]
