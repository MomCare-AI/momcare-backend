"""GET /api/reports/anc-indicators/: each computable indicator's numerator and
denominator on a hand-built cohort, the not-computable list, and reach."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from momcare_platform.core.media.tests.fixtures import enrolled_mother
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.reports.tests.conftest import NORMAL, get, reading

pytestmark = pytest.mark.django_db
URL = "/api/reports/anc-indicators/"


def _set(pregnancy, *, ga_weeks_today: int | None, opened_days_ago: int = 0):
    today = timezone.localdate()
    edd = None if ga_weeks_today is None else today + timedelta(days=280 - ga_weeks_today * 7)
    Pregnancy.objects.filter(pk=pregnancy.pk).update(
        edd=edd, created_at=timezone.now() - timedelta(days=opened_days_ago)
    )


@pytest.fixture
def cohort(hospital):
    """first: 10 weeks, Hb 6.0 (severe). second: 20 weeks, first Hb 10.6 five
    days ago (trimester 2: not anaemic). third (North): 30 weeks, BP today,
    Hb 6.0. fourth: no EDD, Hb 10.8 (11.0 line: anaemic). old: opened a year
    ago (outside the period)."""
    _set(hospital.first.current_pregnancy, ga_weeks_today=10)
    second = hospital.second.current_pregnancy
    _set(second, ga_weeks_today=20)
    reading(second, when=timezone.now() - timedelta(days=5), **(NORMAL | {"hemoglobin": Decimal("10.6")}))
    _set(hospital.third.current_pregnancy, ga_weeks_today=30)
    fourth = enrolled_mother(hospital.a.org, "fourth@report.test", first_name="Noor")
    fourth.refresh_from_db()
    _set(fourth.current_pregnancy, ga_weeks_today=None)
    reading(fourth.current_pregnancy, **(NORMAL | {"hemoglobin": Decimal("10.8")}))
    old = enrolled_mother(hospital.a.org, "old@report.test", first_name="Rabia")
    old.refresh_from_db()
    _set(old.current_pregnancy, ga_weeks_today=8, opened_days_ago=400)
    return hospital


def by_code(body):
    return {item["code"]: item for item in body["indicators"]}


def test_indicators_on_a_known_cohort(client, cohort):
    response = get(client, URL, cohort.admin_auth)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["cohort"]["pregnancies"] == 4
    assert body["cohort"]["without_edd"] == 1
    items = by_code(body)

    first = items["first_contact_by_12_weeks"]
    assert (first["numerator"], first["denominator"]) == (1, 3)
    assert first["excluded"] == {"no_edd": 1}
    assert first["percent"] == 33.3

    bp = items["bp_third_trimester"]
    assert (bp["numerator"], bp["denominator"]) == (1, 1)

    hb = items["hb_measured"]
    assert (hb["numerator"], hb["denominator"]) == (4, 4)

    anaemia = items["anaemia_at_first_hb"]
    # first (6.0), third (6.0), fourth (10.8 < 11.0); second's 10.6 is above the trimester-2 line.
    assert (anaemia["numerator"], anaemia["denominator"]) == (3, 4)
    assert anaemia["severe"] == 2
    for item in body["indicators"]:
        assert item["sources"] and all(code in body["sources"] for code in item["sources"])


def test_second_trimester_line_applies_only_in_trimester_two(client, cohort):
    """The same 10.6 g/dL at 10 weeks is anaemia (11.0 line)."""
    first = cohort.first.current_pregnancy
    reading(first, when=timezone.now() - timedelta(days=1), **(NORMAL | {"hemoglobin": Decimal("10.6")}))
    # Her earlier-recorded 10.6 is now the first value (6.0 came later, today).
    items = by_code(get(client, URL, cohort.admin_auth).json())
    assert items["anaemia_at_first_hb"]["numerator"] == 3
    assert items["anaemia_at_first_hb"]["severe"] == 1


def test_bp_needs_a_reading_in_the_third_trimester(client, cohort):
    third = cohort.third.current_pregnancy
    third.readings.update(recorded_at=timezone.now() - timedelta(weeks=3))  # at 27 weeks
    items = by_code(get(client, URL, cohort.admin_auth).json())
    assert (items["bp_third_trimester"]["numerator"], items["bp_third_trimester"]["denominator"]) == (0, 1)


def test_not_computable_are_listed_with_reasons(client, cohort):
    body = get(client, URL, cohort.admin_auth).json()
    codes = {item["code"]: item for item in body["not_computable"]}
    assert "anc_8_contacts" in codes
    assert all(item["reason"] and item["computable"] is False for item in codes.values())


def test_location_manager_sees_her_branch_only(client, cohort):
    body = get(client, URL, cohort.manager_auth).json()
    assert body["cohort"]["pregnancies"] == 1
    assert by_code(body)["bp_third_trimester"]["numerator"] == 1


def test_other_hospital_and_roles(client, cohort):
    assert get(client, URL, cohort.other_auth).json()["cohort"]["pregnancies"] == 1
    assert get(client, URL, cohort.provider_auth).status_code == 403
    assert get(client, URL, cohort.mother_auth).status_code == 403
