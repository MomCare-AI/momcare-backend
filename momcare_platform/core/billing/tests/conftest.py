"""Fixtures for the Phase 23 billing tests."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.apps import apps
from django.conf import settings
from django.utils import timezone

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.billing.models import Plan
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.users.models import Role, User

CONSOLE = "/api/platform-admin"


@pytest.fixture
def platform_admin(db):
    return User.objects.create_user(
        email="root@momcare.test",
        password=DEFAULT_PASSWORD,
        first_name="Root",
        last_name="Admin",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )


@pytest.fixture
def root(platform_admin, auth):
    return auth(platform_admin.email)


@pytest.fixture
def plan(db):
    return Plan.objects.create(
        code="standard",
        name="Standard",
        monthly_price=Decimal("25000.00"),
        included={"readings": 2, "active_pregnancies": 100},
        unit_prices={"readings": "15.50"},
        feature_keys=["appointments", "nutrition"],
        trial_days=30,
    )


def mother(org, *, first="Ayesha"):
    """A woman with an open pregnancy at ``org`` (no AI summary call)."""
    return onboard_patient(
        organization=org,
        patient_data={
            "first_name": first,
            "last_name": "Bibi",
            "date_of_birth": timezone.now().date() - timedelta(days=9000),
        },
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=20)},
        schedule_summary=False,
    )


def reading(pregnancy, *, source="manual", created_at=None, **values):
    model = apps.get_model("monitoring", "VitalReading")
    row = model.objects.create(
        pregnancy=pregnancy,
        source=source,
        recorded_at=timezone.now() - timedelta(minutes=10),
        systolic_bp=values.get("systolic_bp", 118),
        diastolic_bp=values.get("diastolic_bp", 76),
        heart_rate=values.get("heart_rate", 80),
    )
    if created_at is not None:
        model.objects.filter(pk=row.pk).update(created_at=created_at)
    return row


def last_month_start():
    first_this = timezone.now().date().replace(day=1)
    return (first_this - timedelta(days=1)).replace(day=1)


def post(client, url, headers, body=None):
    return client.post(url, data=body or {}, content_type="application/json", **headers)


def put(client, url, headers, body=None):
    return client.put(url, data=body or {}, content_type="application/json", **headers)


def patch(client, url, headers, body=None):
    return client.patch(url, data=body or {}, content_type="application/json", **headers)


@pytest.fixture
def make_hospital(make_hospital):
    """The shared fixture, with the hospital registered a year ago: a month that
    ended before a hospital existed is never invoiced (review batch 63)."""
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    def _make(name, **kwargs):
        hospital = make_hospital(name, **kwargs)
        Organization.objects.filter(pk=hospital.org.pk).update(created_at=timezone.now() - timedelta(days=400))
        hospital.org.refresh_from_db()
        return hospital

    return _make
