"""Review batch 59: the care-activity worklist counts "today" in HER branch's
zone, like her reminders page. In the caller's zone (staff default to UTC) the
two disagreed on every window edge whenever the branch's date differed from UTC.

The database's clock cannot be mocked, so the branch is put where the date
differs from UTC right now: 14 hours ahead from 10:00 UTC, 11 hours behind
before it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from momcare_platform.core.common.obstetrics import PREGNANCY_LENGTH_DAYS
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.reminders import catalogue

pytestmark = pytest.mark.django_db


def test_the_worklist_and_her_reminders_agree_on_her_branchs_day(client, clinic):
    now = datetime.now(UTC)
    ahead = now.hour >= 10
    zone = "Pacific/Kiritimati" if ahead else "Pacific/Pago_Pago"
    her_today = now.astimezone(ZoneInfo(zone)).date()
    assert her_today != now.date()
    location = clinic.patient.location
    location.timezone = zone
    location.save(update_fields=["timezone"])
    start = catalogue.BY_CODE["gdm_screen"].window_from_days
    assert start is not None
    # Ahead: due on her day (24+0), not yet on UTC's. Behind: not yet on her day, due on UTC's.
    ga = start if ahead else start - 1
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(
        edd=her_today + timedelta(days=PREGNANCY_LENGTH_DAYS - ga), lmp=None, diabetes=Pregnancy.UNKNOWN
    )

    record = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/", **clinic.provider_auth).json()
    state = next(r for r in record["reminders"] if r["code"] == "gdm_screen")["state"]
    assert state == ("due" if ahead else "not_yet")
    listed = client.get("/api/patients/?care_activity=gdm_screen_due&page_size=100", **clinic.provider_auth).json()
    assert (str(clinic.patient.pk) in [row["id"] for row in listed["results"]]) is (state == "due")


def test_the_anc_worklist_and_her_schedule_agree_on_her_branchs_day(client, clinic):
    now = datetime.now(UTC)
    ahead = now.hour >= 10
    zone = "Pacific/Kiritimati" if ahead else "Pacific/Pago_Pago"
    her_today = now.astimezone(ZoneInfo(zone)).date()
    location = clinic.patient.location
    location.timezone = zone
    location.save(update_fields=["timezone"])
    # Contact 1 is overdue from 13+0 (day 91). Ahead: overdue on her day, not on UTC's; behind: the reverse.
    ga = 91 if ahead else 90
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(
        edd=her_today + timedelta(days=PREGNANCY_LENGTH_DAYS - ga),
        lmp=None,
        created_at=now - timedelta(days=300),
    )
    record = client.get(f"/api/pregnancies/{clinic.pregnancy.pk}/anc-schedule/", **clinic.provider_auth).json()
    first = record["contacts"][0]["status"]
    assert first == ("overdue" if ahead else "due")
    listed = client.get(
        "/api/patients/?care_activity=anc_contact_overdue&page_size=100", **clinic.provider_auth
    ).json()
    assert (str(clinic.patient.pk) in [row["id"] for row in listed["results"]]) is (first == "overdue")
