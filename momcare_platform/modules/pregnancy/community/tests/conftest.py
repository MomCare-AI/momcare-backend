"""Shared set-up for the Phase 21 tests: two verified NGOs (each with a field
worker), a coordinator, two hospitals that accept community referrals (and the
staff that work them), and a woman with her own app account (enrolled
nowhere) who can link her NGO record."""

from __future__ import annotations

import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.utils import timezone

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import (
    MOTHER_PASSWORD,
    PASSWORD,
    district,
    make_app_mother,
    make_coordinator,
    make_ngo,
    punjab,
)
from momcare_platform.core.users.models import Role, User

CONSENT = {"status": "granted", "method": "verbal", "text_version": "2026-12-04"}
ACK = {"acknowledged": True, "method": "verbal", "text_version": "2026-12-04"}


def login(client, email, password=PASSWORD) -> dict:
    response = client.post(
        "/api/auth/login/", data={"email": email, "password": password}, content_type="application/json"
    )
    assert response.status_code == 200, response.content
    return {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}


def make_field_worker(ngo, email: str) -> User:
    return User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name="Rubina",
        last_name="Worker",
        role=Role.objects.get(code=settings.ROLE_NGO_FIELD_WORKER),
        ngo=ngo,
    )


def post(client, url, headers, body=None, **extra):
    return client.post(url, data=body if body is not None else {}, content_type="application/json", **headers, **extra)


def put(client, url, headers, body):
    return client.put(url, data=body, content_type="application/json", **headers)


def patch(client, url, headers, body):
    return client.patch(url, data=body, content_type="application/json", **headers)


def cid() -> str:
    return str(uuid.uuid4())


def member_item(name="Shazia Bibi", **extra) -> dict:
    return {
        "type": "member",
        "client_id": cid(),
        "name": name,
        "phone": "03211234567",
        "admin1": punjab().pk,
        "village": "Chak Jhumra",
        "age_years": 24,
        "expected_delivery_month": (timezone.localdate() + timedelta(days=120)).strftime("%Y-%m"),
        "consent": dict(CONSENT),
        **extra,
    }


def visit_item(member_id=None, member_client_id=None, **extra) -> dict:
    item = {
        "type": "visit",
        "client_id": cid(),
        "visited_at": (timezone.now() - timedelta(hours=1)).isoformat(),
        "phase": "antenatal",
        **extra,
    }
    if member_id:
        item["member"] = str(member_id)
    if member_client_id:
        item["member_client_id"] = member_client_id
    return item


def sync(client, headers, items, **extra):
    return post(client, "/api/ngo/field/sync/", headers, {"items": items}, **extra)


def register(client, headers, **extra) -> str:
    """One woman through the field sync; her member id."""
    response = sync(client, headers, [member_item(**extra)])
    assert response.status_code == 200, response.content
    result = response.json()["results"][0]
    assert result["status"] == "created", result
    return result["id"]


@pytest.fixture
def field(make_hospital, make_staff, client):
    lahore = district("Lahore")
    one = make_ngo("Lady Health Trust", band_code="LHT", areas=[(punjab(), None)])
    two = make_ngo("Other Outreach", band_code="OTH", areas=[(punjab(), None)])
    worker = make_field_worker(one.ngo, "rubina@lht.test")
    other_worker = make_field_worker(one.ngo, "nasreen@lht.test")
    far_worker = make_field_worker(two.ngo, "far@oth.test")
    coordinator = make_coordinator(one.ngo, "coordinator@lht.test")
    hospital = make_hospital("Services Hospital")
    other_hospital = make_hospital("Mayo Clinic")
    care_manager = make_staff(hospital.org, settings.ROLE_CARE_MANAGER, "cm@services.test")
    provider = make_staff(hospital.org, settings.ROLE_PROVIDER, "provider@services.test")
    mother = make_app_mother("shazia@mother.test", first_name="Shazia")
    return SimpleNamespace(
        lahore=lahore,
        one=one,
        two=two,
        worker=worker,
        other_worker=other_worker,
        far_worker=far_worker,
        coordinator=coordinator,
        hospital=hospital,
        other_hospital=other_hospital,
        care_manager=care_manager,
        provider=provider,
        mother=mother,
        worker_auth=lambda: login(client, worker.email),
        other_worker_auth=lambda: login(client, other_worker.email),
        far_worker_auth=lambda: login(client, far_worker.email),
        coordinator_auth=lambda: login(client, coordinator.email),
        ngo_admin=lambda: login(client, one.admin.email),
        ngo_two_admin=lambda: login(client, two.admin.email),
        hospital_admin=lambda: login(client, hospital.admin.email, DEFAULT_PASSWORD),
        other_hospital_admin=lambda: login(client, other_hospital.admin.email, DEFAULT_PASSWORD),
        care_manager_auth=lambda: login(client, care_manager.email, DEFAULT_PASSWORD),
        provider_auth=lambda: login(client, provider.email, DEFAULT_PASSWORD),
        mother_auth=lambda: login(client, mother.email, MOTHER_PASSWORD),
    )
