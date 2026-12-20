"""Review batch 64: after her episode ends,

* her app's replay of a screening saved before gets the stored row (it was
  refused 403 "enrolment required" before the service's replay rule ran);
* a positive screen nobody followed up stays on the follow-up activity (a
  total raises no alert, so the discharge went through and the need vanished).
"""

from __future__ import annotations

import uuid

import pytest

from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.mental_health.tests.test_phase18_screening import (
    epds,
    post,
    screenings_url,
)

pytestmark = pytest.mark.django_db

MINE = "/api/my-mental-health-screenings/"


def test_her_replay_after_the_episode_ended_returns_the_stored_row(client, clinic):
    body = {"instrument": "epds", "answers": epds(q10=1), "client_id": str(uuid.uuid4())}
    first = post(client, MINE, clinic.mother_auth, body)
    assert first.status_code == 201, first.content
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(status="delivered")
    again = post(client, MINE, clinic.mother_auth, body)
    assert again.status_code == 200, again.content
    assert again.json()["id"] == first.json()["id"]


def test_a_new_screening_after_the_episode_ended_is_still_refused(client, clinic):
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(status="delivered")
    body = {"instrument": "epds", "answers": epds(), "client_id": str(uuid.uuid4())}
    response = post(client, MINE, clinic.mother_auth, body)
    assert response.status_code == 403 and response.json()["code"] == "enrolment_required"


def test_an_unanswered_positive_screen_outlives_the_episode(client, clinic):
    params = {"care_activity": "mental_health_follow_up"}
    positive = post(
        client,
        screenings_url(clinic.pregnancy),
        clinic.provider_auth,
        {"instrument": "phq9", "answers": [2] * 5 + [0] * 4},
    ).json()
    assert positive["follow_up_pending"] is True
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(status="delivered")
    assert client.get("/api/patients/", params, **clinic.provider_auth).json()["count"] == 1
    url = f"/api/mental-health-screenings/{positive['id']}/follow-ups/"
    assert post(client, url, clinic.nurse_auth, {"outcome": "referred", "note": "Seen."}).status_code == 201
    assert client.get("/api/patients/", params, **clinic.provider_auth).json()["count"] == 0
