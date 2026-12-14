"""Review batch 23: the birth's day is her hospital's day.

Failed before the fix: the day was taken in the server's zone (UTC), so a birth
at 02:00 in Karachi was filed the day before -- its postnatal day, gestational
age at birth and the episode's outcome date one day off.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from momcare_platform.core.locations.models import Location
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord
from momcare_platform.modules.pregnancy.delivery.tests.conftest import at_weeks, birth_body, birth_url, put

pytestmark = pytest.mark.django_db

KARACHI = ZoneInfo("Asia/Karachi")


def _two_am_karachi():
    """The latest 02:00 in Karachi that is already past: 21:00 UTC the day before."""
    now = timezone.localtime(timezone.now(), KARACHI)
    day = now.date() if now.time() >= time(2, 30) else now.date() - timedelta(days=1)
    return datetime.combine(day, time(2, 0), tzinfo=KARACHI)


def test_a_birth_after_midnight_in_karachi_is_filed_on_that_day(client, clinic):
    Location.objects.filter(pk=clinic.patient.location_id).update(timezone="Asia/Karachi")
    at_weeks(clinic.pregnancy, 39)
    born = _two_am_karachi()
    body = birth_body()
    body["delivered_at"] = born.isoformat()
    response = put(client, birth_url(clinic.pregnancy), clinic.provider_auth, body)
    assert response.status_code == 201, response.content

    record = BirthRecord.objects.get(pregnancy=clinic.pregnancy)
    assert record.delivered_on == born.date()
    assert record.delivered_at.astimezone(ZoneInfo("UTC")).date() != born.date()  # the case under test
    her_today = timezone.localtime(timezone.now(), KARACHI).date()
    assert response.json()["postnatal_day"] == (her_today - born.date()).days
