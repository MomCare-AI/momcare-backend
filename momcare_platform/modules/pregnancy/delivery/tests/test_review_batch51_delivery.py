"""Review batch 51: after the birth.

* Her next postnatal check-up is dated on her own calendar (a birth at 02:00
  in Lahore is 21:00 UTC the day before: the date read a day early).
* Discharging without a status, when every baby is recorded stillborn, ends
  the episode as a stillbirth; "stillbirth" is refused if a baby was born alive.
* A self-harm answer while the earlier one's alert is acknowledged reopens it
  and tells the care team again.
* Her app's replay of a screening stored before the discharge returns it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.alerts.services import acknowledge_alert
from momcare_platform.modules.pregnancy.delivery import pnc_schedule
from momcare_platform.modules.pregnancy.delivery.tests.conftest import post, record_birth
from momcare_platform.modules.pregnancy.mental_health import services as screening_services
from momcare_platform.modules.pregnancy.mental_health.tests.test_phase18_screening import epds

pytestmark = pytest.mark.django_db

STILLBORN = [{"order": 1, "outcome": "fresh_stillbirth", "sex": "female", "birth_weight_g": 2900}]


def test_her_next_check_up_is_dated_on_her_own_calendar():
    delivered = datetime(2026, 3, 9, 21, 0, tzinfo=UTC)  # 10 Mar, 02:00 in Karachi
    rows = pnc_schedule.contact_statuses(delivered_at=delivered, now=delivered + timedelta(hours=2), held={1: [1]})
    nxt = pnc_schedule.her_next_contact(rows, ZoneInfo("Asia/Karachi"))
    assert nxt is not None
    message = nxt["message"]["en"]
    opens = next(r for r in rows if r["number"] == 2)["window"]["opens_at"].astimezone(ZoneInfo("Asia/Karachi"))
    assert f"{opens:%d %b %Y}" in message
    assert opens.date() != next(r for r in rows if r["number"] == 2)["window"]["opens_at"].date()


def test_a_discharge_after_a_stillbirth_ends_as_one(client, clinic):
    record_birth(client, clinic, newborns=STILLBORN)
    response = post(
        client, f"/api/pregnancies/{clinic.pregnancy.pk}/discharge/", clinic.provider_auth, {"reason": "other"}
    )
    assert response.status_code == 200, response.content
    assert Pregnancy.objects.get(pk=clinic.pregnancy.pk).status == Pregnancy.STATUS_STILLBIRTH


def test_stillbirth_is_refused_when_a_baby_was_born_alive(client, clinic):
    record_birth(client, clinic)  # a live birth
    response = post(
        client,
        f"/api/pregnancies/{clinic.pregnancy.pk}/discharge/",
        clinic.provider_auth,
        {"reason": "other", "status": "stillbirth"},
    )
    assert response.status_code == 400, response.content
    assert Pregnancy.objects.get(pk=clinic.pregnancy.pk).status == Pregnancy.STATUS_ACTIVE


def test_a_new_self_harm_answer_reopens_an_acknowledged_alert(clinic):
    def screen():
        screening_services.record_screening(
            clinic.pregnancy, instrument="epds", answers=epds(q10=2), mode="self", by=clinic.patient.user
        )

    screen()
    alert = Alert.objects.get(pregnancy=clinic.pregnancy, source=Alert.SOURCE_MENTAL_HEALTH)
    acknowledge_alert(alert, clinic.provider)
    told_before = Notification.objects.filter(recipient=clinic.provider).count()
    screen()
    alert.refresh_from_db()
    assert alert.status == Alert.STATUS_OPEN
    assert Notification.objects.filter(recipient=clinic.provider).count() > told_before


def test_her_replay_after_the_discharge_returns_the_stored_screening(clinic):
    client_id = uuid.uuid4()
    kwargs = {
        "instrument": "epds",
        "answers": epds(),
        "mode": "self",
        "by": clinic.patient.user,
        "client_id": client_id,
    }
    stored, created = screening_services.record_screening(clinic.pregnancy, **kwargs)
    assert created
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(status="delivered")
    clinic.pregnancy.refresh_from_db()
    again, created_again = screening_services.record_screening(clinic.pregnancy, **kwargs)
    assert (again.pk, created_again) == (stored.pk, False)
