"""Review batch 25: hospital-side reminders and ANC schedule use her hospital's date.

Each test failed before its fix: the server's date (UTC) was "today", so for
hours at every midnight a dose given today was refused as in the future (or one
dated tomorrow accepted), and the staff ANC schedule's day disagreed with the
one her app showed.
"""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from momcare_platform.core.locations.models import Location
from momcare_platform.modules.pregnancy.reminders.tests.test_phase17_reminders import action_url, at_weeks, post

pytestmark = pytest.mark.django_db


def _zone_a_day_off_utc() -> str:
    now = timezone.now()
    for name in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):
        if timezone.localtime(now, ZoneInfo(name)).date() != now.date():
            return name
    raise AssertionError("unreachable")


@pytest.fixture
def far_zone(clinic):
    zone = _zone_a_day_off_utc()
    Location.objects.filter(pk=clinic.patient.location_id).update(timezone=zone)
    return timezone.localtime(timezone.now(), ZoneInfo(zone)).date()


def test_a_dose_given_on_her_today_is_accepted_and_her_tomorrow_refused(client, clinic, far_zone):
    at_weeks(clinic.pregnancy, 26)
    url = action_url(clinic.pregnancy, "gdm_screen")
    tomorrow = post(
        client, url, clinic.provider_auth, {"action": "done", "done_on": str(far_zone + timedelta(days=1))}
    )
    assert tomorrow.status_code == 400 and "done_on" in tomorrow.json()
    today = post(client, url, clinic.provider_auth, {"action": "done", "done_on": str(far_zone)})
    assert today.status_code == 201, today.content


def test_the_staff_anc_schedule_uses_her_day(client, clinic, far_zone):
    body = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/anc-schedule/", **clinic.provider_auth).json()
    assert body["as_of"] == str(far_zone)
