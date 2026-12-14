"""Review batch 27: the receiving hospital cannot correct what the sender recorded.

Each test failed before its fix: a visit (24 h correction window) or a birth
record (72 h) written at the sending hospital moved with her, and any clinician
of the receiving hospital could rewrite it inside the window.
"""

from __future__ import annotations

import pytest

from momcare_platform.modules.pregnancy.delivery.tests.conftest import at_weeks, birth_body, birth_url, put
from momcare_platform.modules.pregnancy.transfers.tests.conftest import post, request_body

pytestmark = pytest.mark.django_db


def _accept(client, world):
    asked = post(client, "/api/patient-transfers/", world.sender_auth, request_body(world))
    assert asked.status_code == 201, asked.content
    done = post(
        client,
        f"/api/patient-transfers/{asked.json()['id']}/accept/",
        world.receiver_auth,
        {"location": str(world.r_branch.id), "mrn": "RCV-0042"},
    )
    assert done.status_code == 200, done.content


def test_a_visit_recorded_at_the_sender_cannot_be_corrected_by_the_receiver(client, world):
    visit = post(client, f"/api/pregnancies/{world.pregnancy.pk}/visits/", world.provider_auth, {"weight_kg": "61.0"})
    assert visit.status_code == 201, visit.content
    _accept(client, world)

    url = f"/api/visits/{visit.json()['id']}/"
    edit = client.patch(url, data={"weight_kg": "70.0"}, content_type="application/json", **world.r_provider_auth)
    assert edit.status_code == 409 and edit.json()["code"] == "recorded_elsewhere"
    # Her new hospital's own visit is still theirs to correct.
    own = post(client, f"/api/pregnancies/{world.pregnancy.pk}/visits/", world.r_provider_auth, {"weight_kg": "62.0"})
    assert own.status_code == 201, own.content
    fixed = client.patch(
        f"/api/visits/{own.json()['id']}/",
        data={"weight_kg": "62.5"},
        content_type="application/json",
        **world.r_provider_auth,
    )
    assert fixed.status_code == 200, fixed.content


def test_a_birth_recorded_at_the_sender_cannot_be_corrected_by_the_receiver(client, world):
    at_weeks(world.pregnancy, 39)
    first = put(client, birth_url(world.pregnancy), world.provider_auth, birth_body())
    assert first.status_code == 201, first.content
    _accept(client, world)

    again = put(client, birth_url(world.pregnancy), world.r_provider_auth, birth_body(hours_ago=20))
    assert again.status_code == 409 and again.json()["code"] == "recorded_elsewhere"
