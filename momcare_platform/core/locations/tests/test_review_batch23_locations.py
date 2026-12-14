"""Review batch 23: branches.

Each test failed before its fix:
- a move into a branch checked a stale copy of it, so patients were moved into
  a branch deactivated meanwhile;
- the branch list ran two queries per branch (patient count, date format).
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.locations.models import Location
from momcare_platform.core.locations.services import LocationError, move_patients_to_location
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.patients.services import onboard_patient

pytestmark = pytest.mark.django_db


def _patient(org, location, name):
    patient = onboard_patient(
        organization=org,
        patient_data={"first_name": name, "last_name": "Bibi"},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=20)},
    )
    Patient.objects.filter(pk=patient.pk).update(location=location)
    return patient


def test_a_move_into_a_branch_closed_meanwhile_is_refused(make_hospital):
    hospital = make_hospital("Branch Race Hospital")
    source = Location.objects.create(organization=hospital.org, name="North")
    target = Location.objects.create(organization=hospital.org, name="South")
    patient = _patient(hospital.org, source, "Hira")
    Location.objects.filter(pk=target.pk).update(is_active=False)  # deactivated after the view read it

    with pytest.raises(LocationError):
        move_patients_to_location(source, target, move_all=True)
    patient.refresh_from_db()
    assert patient.location_id == source.pk


def test_deactivating_answers_the_deactivated_branch(client, make_hospital, auth):
    hospital = make_hospital("Branch Close Hospital")
    spare = Location.objects.create(organization=hospital.org, name="Spare")
    response = client.post(f"/api/locations/{spare.pk}/deactivate/", **auth(hospital.admin.email))
    assert response.status_code == 200, response.content
    assert response.json()["is_active"] is False


def _selects(client, headers) -> int:
    with CaptureQueriesContext(connection) as ctx:
        response = client.get("/api/locations/", **headers)
    assert response.status_code == 200, response.content
    return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT"))


def test_the_branch_list_costs_the_same_for_two_or_six_branches(client, make_hospital, auth):
    few = make_hospital("Few Branches Hospital")
    many = make_hospital("Many Branches Hospital")
    for i in range(2):
        location = Location.objects.create(organization=few.org, name=f"Few {i}")
        _patient(few.org, location, f"Few{i}")
    for i in range(6):
        location = Location.objects.create(organization=many.org, name=f"Many {i}")
        _patient(many.org, location, f"Many{i}")
    few_headers, many_headers = auth(few.admin.email), auth(many.admin.email)
    _selects(client, few_headers)  # warm the per-request caches alike
    _selects(client, many_headers)
    assert _selects(client, few_headers) == _selects(client, many_headers)
    counts = {
        row["name"]: row["active_patient_count"]
        for row in client.get("/api/locations/", **many_headers).json()["results"]
    }
    assert counts["Many 0"] == 1
