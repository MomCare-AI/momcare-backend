"""Review batch 38: ``?low_stock=true`` keeps the other filters.

Failed before the fix: the low-stock branch rebuilt the list from scratch, so
``?category=ifa_tablets&low_stock=true`` returned every category's low items.
"""

from __future__ import annotations

import pytest

from momcare_platform.modules.pregnancy.community.tests.conftest import post

pytestmark = pytest.mark.django_db
SUPPLIES = "/api/ngo/supplies/"


def test_low_stock_stays_within_the_category_asked_for(client, field):
    headers = field.coordinator_auth()
    ids = {}
    for name, category in (("IFA", "ifa_tablets"), ("ORS", "ors")):
        response = post(
            client, SUPPLIES, headers, {"name": name, "category": category, "unit": "unit", "reorder_level": 10}
        )
        assert response.status_code == 201, response.content
        ids[category] = response.json()["id"]

    both = client.get(SUPPLIES, {"low_stock": "true"}, **headers).json()
    assert {row["id"] for row in both["results"]} == set(ids.values())  # both are at 0, below 10
    ifa = client.get(SUPPLIES, {"low_stock": "true", "category": "ifa_tablets"}, **headers).json()
    assert [row["id"] for row in ifa["results"]] == [ids["ifa_tablets"]]
