"""Review batch 54: changing only the portion of a food logged by weight is
refused; it kept the old count for the new portion (150 g became ~297 g)."""

import pytest

pytestmark = pytest.mark.django_db
ENTRIES = "/api/my-nutrition/entries/"


def _patch(client, clinic, entry_id, body):
    return client.patch(f"{ENTRIES}{entry_id}/", data=body, content_type="application/json", **clinic.mother_auth)


def _lentils(client, clinic, grams):
    response = client.post(
        ENTRIES,
        data={"meal_slot": "lunch", "provider": "local", "food_id": "lentils_cooked", "grams": grams},
        content_type="application/json",
        **clinic.mother_auth,
    )
    assert response.status_code == 201, response.content
    return response.json()


def test_a_new_portion_without_its_count_is_refused(client, clinic):
    entry = _lentils(client, clinic, 150)
    response = _patch(client, clinic, entry["id"], {"serving_id": "m1"})
    assert response.status_code == 400, response.content
    unchanged = client.get(f"{ENTRIES}{entry['id']}/", **clinic.mother_auth).json()
    assert unchanged["servings"] == entry["servings"] and unchanged["serving_grams"] == entry["serving_grams"]


def test_a_new_portion_with_its_count_is_applied(client, clinic):
    entry = _lentils(client, clinic, 150)
    response = _patch(client, clinic, entry["id"], {"serving_id": "m1", "servings": 1})
    assert response.status_code == 200, response.content
