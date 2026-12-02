"""Phase 12 set-up: one hospital with two branches, and a second hospital.

Hospital A: the main branch (two mothers) and "North Wing" (one mother),
managed by a nurse -- the location manager whose report is limited to it. A
provider is on the care team of the two main-branch mothers. Hospital B has a
mother with a High reading and alert, which must never reach A's figures.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.utils import timezone

from momcare_platform.core.locations.models import Location
from momcare_platform.core.media.tests.fixtures import MOTHER_PASSWORD, enrolled_mother
from momcare_platform.core.patients.models import Patient
from momcare_platform.modules.pregnancy.transfers.tests.conftest import (  # noqa: F401 - Phase 11 fixtures
    completed,
    requested,
    world,
)
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

HIGH = {
    "systolic_bp": 185,
    "diastolic_bp": 125,
    "body_temp_f": Decimal("103.0"),
    "heart_rate": 130,
    "hemoglobin": Decimal("6.0"),
    "blood_glucose": 250,
    "stress_score": 9,
    "phys_activity_score": 1,
}
NORMAL = {
    "systolic_bp": 112,
    "diastolic_bp": 72,
    "body_temp_f": Decimal("98.4"),
    "heart_rate": 78,
    "hemoglobin": Decimal("12.5"),
    "blood_glucose": 85,
    "stress_score": 2,
    "phys_activity_score": 5,
}


def reading(pregnancy, *, when=None, source=VitalReading.SOURCE_MANUAL, **values):
    return VitalReading.objects.create(
        pregnancy=pregnancy,
        source=source,
        recorded_at=when or timezone.now() - timedelta(minutes=5),
        **(values or NORMAL),
    )


def get(client, url, headers, **params):
    return client.get(url, data=params, **headers)


def post(client, url, headers, body):
    return client.post(url, data=body, content_type="application/json", **headers)


@pytest.fixture
def hospital(make_hospital, make_staff, auth):
    a = make_hospital("Report Hospital")
    b = make_hospital("Elsewhere Hospital")
    provider = make_staff(a.org, settings.ROLE_PROVIDER, "provider@report.test")
    manager = make_staff(a.org, settings.ROLE_NURSE, "manager@report.test")
    plain_nurse = make_staff(a.org, settings.ROLE_NURSE, "nurse@report.test")
    care_manager = make_staff(a.org, settings.ROLE_CARE_MANAGER, "cm@report.test")
    b_provider = make_staff(b.org, settings.ROLE_PROVIDER, "bprovider@elsewhere.test")

    first = enrolled_mother(a.org, "first@report.test", first_name="Ayesha")
    second = enrolled_mother(a.org, "second@report.test", first_name="Hina")
    main = first.location
    north = Location.objects.create(organization=a.org, name="North Wing", location_manager=manager)
    manager.locations.add(north)
    third = enrolled_mother(a.org, "third@report.test", first_name="Zara")
    Patient.objects.filter(pk=third.pk).update(location=north)
    third.refresh_from_db()
    far = enrolled_mother(b.org, "far@elsewhere.test", first_name="Sana")
    for patient in (first, second, third, far):
        patient.refresh_from_db()

    for patient in (first, second):
        preg = patient.current_pregnancy
        preg.provider = provider.staff
        preg.care_manager = care_manager.staff
        preg.save(update_fields=["provider", "care_manager", "updated_at"])
    far_preg = far.current_pregnancy
    far_preg.provider = b_provider.staff
    far_preg.save(update_fields=["provider", "updated_at"])

    # A High reading at A's main branch (risk + alert) and at B (never in A's report).
    reading(first.current_pregnancy, **HIGH)
    reading(second.current_pregnancy)
    reading(third.current_pregnancy, **HIGH)
    reading(far.current_pregnancy, **HIGH)

    return SimpleNamespace(
        a=a,
        b=b,
        provider=provider,
        manager=manager,
        plain_nurse=plain_nurse,
        care_manager=care_manager,
        b_provider=b_provider,
        first=first,
        second=second,
        third=third,
        far=far,
        main=main,
        north=north,
        admin_auth=auth(a.admin.email),
        provider_auth=auth(provider.email),
        manager_auth=auth(manager.email),
        nurse_auth=auth(plain_nurse.email),
        care_manager_auth=auth(care_manager.email),
        other_auth=auth(b.admin.email),
        b_provider_auth=auth(b_provider.email),
        mother_auth=auth("first@report.test", MOTHER_PASSWORD),
    )
