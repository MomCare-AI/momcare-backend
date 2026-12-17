"""Review batch 43: her food and water log cannot be changed once her episode ends.

Failed before the fix: entry/drink PATCH and DELETE (and a photo confirm)
found the row by its id and checked only the day, so a discharged episode
still took writes (D18: her log is written only while she is enrolled).
"""

from __future__ import annotations

import pytest

from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.nutrition.tests.test_nutrition_api import log_lentils, patch_
from momcare_platform.modules.pregnancy.nutrition.tests.test_water_log import WATER, post

pytestmark = pytest.mark.django_db


def _end(clinic):
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(status=Pregnancy.STATUS_DELIVERED)


def test_an_entry_cannot_be_edited_or_removed_after_discharge(client, clinic):
    created = log_lentils(client, clinic)
    assert created.status_code == 201, created.content
    url = f"/api/my-nutrition/entries/{created.json()['id']}/"
    _end(clinic)
    assert patch_(client, url, clinic.mother_auth, {"note": "x"}).status_code == 403
    assert client.delete(url, **clinic.mother_auth).status_code == 403


def test_a_drink_cannot_be_edited_after_discharge(client, clinic):
    created = post(client, clinic.mother_auth, {"amount_ml": 250})
    assert created.status_code == 201, created.content
    url = f"{WATER}{created.json()['id']}/"
    _end(clinic)
    assert patch_(client, url, clinic.mother_auth, {"amount_ml": 300}).status_code == 403
    assert client.delete(url, **clinic.mother_auth).status_code == 403
