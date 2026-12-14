"""Review batch 22: the app's launch config and structured addresses.

Each test failed before its fix:
- an X-App-Version of 4,301 digits answered 500 (int() refuses that many);
- the launch config ran under the anonymous 100/day limit per address;
- a province changed or cleared without a district kept the old district
  (a district with no province, or a 400 on a field never sent).
"""

from __future__ import annotations

import pytest

from momcare_platform.core.geo.models import AdminArea
from momcare_platform.core.locations.api.serializers import LocationSerializer
from momcare_platform.core.locations.models import Location

pytestmark = pytest.mark.django_db

CONFIG = "/api/app/config/"


def test_a_huge_app_version_is_unreadable_not_a_crash(client):
    response = client.get(CONFIG, HTTP_X_APP_VERSION="1." + "9" * 4301)
    assert response.status_code == 200
    assert response.json()["update_required"] is None
    # An ordinary version still compares.
    assert client.get(CONFIG, HTTP_X_APP_VERSION="0.0.1").json()["update_required"] is not None


def test_the_launch_config_is_not_capped_at_a_hundred_a_day(client):
    for _ in range(101):
        response = client.get(CONFIG)
    assert response.status_code == 200


@pytest.fixture
def located(make_hospital):
    hospital = make_hospital("Address Batch Hospital")
    punjab = AdminArea.objects.get(code="PK-PB")
    lahore = AdminArea.objects.get(parent=punjab, name="Lahore")
    return Location.objects.create(
        organization=hospital.org, name="Main Branch", country_code="PK", admin1=punjab, admin2=lahore
    )


def _patch(location, body):
    serializer = LocationSerializer(location, data=body, partial=True)
    return serializer


def test_clearing_the_province_clears_its_district(located):
    serializer = _patch(located, {"admin1": None})
    assert serializer.is_valid(), serializer.errors
    saved = serializer.save()
    assert saved.admin1 is None and saved.admin2 is None


def test_another_province_without_a_district_drops_the_old_district(located):
    sindh = AdminArea.objects.get(code="PK-SD")
    serializer = _patch(located, {"admin1": sindh.id})
    assert serializer.is_valid(), serializer.errors
    saved = serializer.save()
    assert saved.admin1 == sindh and saved.admin2 is None


def test_the_same_province_keeps_its_district(located):
    serializer = _patch(located, {"admin1": located.admin1_id})
    assert serializer.is_valid(), serializer.errors
    assert serializer.save().admin2 is not None
