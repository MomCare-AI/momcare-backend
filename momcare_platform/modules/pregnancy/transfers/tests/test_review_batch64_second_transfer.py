"""Review batch 64: a second transfer (A -> B -> C) copied the first
hospital's bookings and staff names into B's frozen copy. The snapshot is
built under the acceptance's bypass: it now holds only the sender's own
bookings, and names only the sender's own people."""

from __future__ import annotations

import pytest

from momcare_platform.core.locations.models import Location
from momcare_platform.modules.pregnancy.transfers.tests.conftest import post

pytestmark = pytest.mark.django_db


def _onward(world, client, completed):
    Location.objects.create(organization=world.bystander.org, name="Bystander Main")
    asked = post(
        client,
        "/api/patient-transfers/",
        world.receiver_auth,
        {
            "patient": str(world.patient.id),
            "to_organization": str(world.bystander.org.id),
            "reason": "higher_level_care",
        },
    )
    assert asked.status_code == 201, asked.content
    accepted = post(client, f"/api/patient-transfers/{asked.json()['id']}/accept/", world.bystander_auth, {})
    assert accepted.status_code == 200, accepted.content
    listing = client.get("/api/transferred-patients/", **world.receiver_auth).json()
    assert listing["count"] == 1
    return client.get(f"/api/transferred-patients/{listing['results'][0]['id']}/", **world.receiver_auth).json()


def test_the_second_senders_copy_holds_none_of_the_first_hospitals_bookings(world, client, completed):
    record = _onward(world, client, completed)["record"]
    assert record["appointments"] == []


def test_the_second_senders_copy_names_none_of_the_first_hospitals_staff(world, client, completed):
    record = _onward(world, client, completed)["record"]
    assert [row["by"] for row in record["instructions"]] == [""]


def test_the_first_senders_copy_keeps_its_bookings_and_names(world, client, completed):
    listing = client.get("/api/transferred-patients/", **world.sender_auth).json()
    record = client.get(f"/api/transferred-patients/{listing['results'][0]['id']}/", **world.sender_auth).json()[
        "record"
    ]
    assert len(record["appointments"]) == 2
    assert record["instructions"][0]["by"] == world.provider.get_full_name()
