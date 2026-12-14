"""Review batch 22: medicine schedules and the missed-days flag.

Each test failed before its fix:
- a taken dose cleared the flag and the next hourly sweep reopened it over
  the same three days, telling the care team and her again;
- a stopped (or ended) schedule put back kept its old start date, so the
  stopped days became missed doses and flagged her at once;
- the staff timeline stored placeholder doses for any future range asked.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.adherence import services
from momcare_platform.modules.pregnancy.adherence.models import MedicationDose, MedicationMissedFlag
from momcare_platform.modules.pregnancy.adherence.tests.test_adherence import (  # noqa: F401 -- fixtures
    medication,
    plan,
    put,
    schedule_url,
)
from momcare_platform.modules.pregnancy.shared import local_today

pytestmark = pytest.mark.django_db


def _notices(clinic) -> int:
    return Notification.objects.filter(recipient=clinic.provider, notification_type="medication_missed").count()


def test_a_cleared_flag_is_not_reopened_over_the_same_missed_days(clinic, medication):  # noqa: F811
    today = local_today(clinic.pregnancy)
    services.save_schedule(
        medication, times=["08:00"], start_date=today - timedelta(days=3), end_date=None, by=clinic.provider
    )
    assert services.evaluate_missed(clinic.pregnancy, today=today) is not None
    dose = services.doses_for(clinic.pregnancy, today, today).first()
    services.confirm_dose(dose, status="taken", by=clinic.patient.user)

    # The next hourly sweep: the same three missed days, no open flag.
    assert services.evaluate_missed(clinic.pregnancy, today=today) is None
    assert MedicationMissedFlag.objects.count() == 1
    assert _notices(clinic) == 1

    # A streak that starts after the day the flag was cleared is a new one.
    zone = resolve_location_tz(clinic.pregnancy.patient.location)
    long_ago = timezone.make_aware(datetime.combine(today - timedelta(days=4), time(12)), zone)
    MedicationMissedFlag.objects.update(cleared_at=long_ago)
    assert services.evaluate_missed(clinic.pregnancy, today=today) is not None
    assert _notices(clinic) == 2


def test_a_stopped_schedule_put_back_starts_today(client, clinic, medication):  # noqa: F811
    today = local_today(clinic.pregnancy)
    schedule = services.save_schedule(
        medication, times=["08:00"], start_date=today - timedelta(days=10), end_date=None, by=clinic.provider
    )
    services.stop_schedule(schedule, by=clinic.provider)

    response = put(client, schedule_url(medication), clinic.provider_auth, {"times": ["08:00"]})
    assert response.status_code == 200, response.content
    assert response.json()["start_date"] == today.isoformat()
    assert services.evaluate_missed(clinic.pregnancy, today=today) is None
    assert not MedicationDose.objects.filter(scheduled_date__lt=today).exists()

    # Asking for the stopped days back is refused, as any past start is.
    back = put(
        client,
        schedule_url(medication),
        clinic.provider_auth,
        {"times": ["08:00"], "start_date": (today - timedelta(days=10)).isoformat()},
    )
    assert back.status_code == 400 and "start_date" in back.json()


def test_an_ended_schedule_put_back_starts_today(client, clinic, medication):  # noqa: F811
    today = local_today(clinic.pregnancy)
    services.save_schedule(
        medication,
        times=["08:00"],
        start_date=today - timedelta(days=10),
        end_date=today - timedelta(days=5),
        by=clinic.provider,
    )
    response = put(client, schedule_url(medication), clinic.provider_auth, {"times": ["08:00"], "end_date": None})
    assert response.status_code == 200, response.content
    assert response.json()["start_date"] == today.isoformat()
    assert services.evaluate_missed(clinic.pregnancy, today=today) is None


def test_a_running_schedule_keeps_its_start_date(client, clinic, medication):  # noqa: F811
    today = local_today(clinic.pregnancy)
    services.save_schedule(
        medication, times=["08:00"], start_date=today - timedelta(days=4), end_date=None, by=clinic.provider
    )
    response = put(client, schedule_url(medication), clinic.provider_auth, {"times": ["08:00", "20:00"]})
    assert response.status_code == 200, response.content
    assert response.json()["start_date"] == (today - timedelta(days=4)).isoformat()


def test_the_timeline_stores_no_future_doses(client, clinic, medication):  # noqa: F811
    today = local_today(clinic.pregnancy)
    services.save_schedule(medication, times=["08:00"], start_date=today, end_date=None, by=clinic.provider)
    url = f"/api/pregnancies/{clinic.pregnancy.pk}/medication-adherence/"
    response = client.get(
        url, {"from": today.isoformat(), "to": (today + timedelta(days=60)).isoformat()}, **clinic.nurse_auth
    )
    assert response.status_code == 200, response.content
    assert not MedicationDose.objects.filter(scheduled_date__gt=today).exists()
    assert MedicationDose.objects.filter(scheduled_date=today).count() == 1
