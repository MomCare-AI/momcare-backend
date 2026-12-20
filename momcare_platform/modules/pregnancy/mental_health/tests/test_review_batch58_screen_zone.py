"""Review batch 58: the depression-screen care activity counts the birth day in
her branch's zone, like her reminder. In the caller's zone (UTC for staff) a
birth at 02:00 in Karachi was a day earlier: listed as due on postnatal day 13."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord
from momcare_platform.modules.pregnancy.delivery.tests.conftest import at_weeks
from momcare_platform.modules.pregnancy.reminders import catalogue
from momcare_platform.modules.pregnancy.reminders import services as reminders

pytestmark = pytest.mark.django_db

KARACHI = ZoneInfo("Asia/Karachi")


@pytest.mark.parametrize("days_after", [13, 14])
def test_the_sql_and_the_rule_agree_for_a_birth_after_local_midnight(clinic, days_after):
    at_weeks(clinic.pregnancy, 30)
    location = clinic.patient.location
    location.timezone = "Asia/Karachi"
    location.save(update_fields=["timezone"])
    born = datetime(2026, 12, 1, 2, 0, tzinfo=KARACHI)  # 21:00 UTC on 30 November
    BirthRecord.objects.create(
        organization=clinic.a.org,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        delivered_at=born,
        place="home",
        mode="spontaneous_vaginal",
        recorded_by=clinic.provider,
    )
    today = date(2026, 12, 1) + timedelta(days=days_after)
    pregnancy = Pregnancy.objects.get(pk=clinic.pregnancy.pk)
    spec = catalogue.BY_CODE["epds_screen"]
    body = reminders.reminder_payload(
        spec,
        pregnancy,
        list(reminders.actions_by_code(pregnancy, clinic.a.org.pk).get("epds_screen", [])),
        today=today,
        organization_id=clinic.a.org.pk,
    )
    with bypass_rls():
        listed = reminders.pregnancies_with_due_screen(Pregnancy.objects.filter(pk=pregnancy.pk), today=today).exists()
    assert body["state"] == ("not_yet" if days_after == 13 else "due")
    assert listed == (body["state"] == "due")
