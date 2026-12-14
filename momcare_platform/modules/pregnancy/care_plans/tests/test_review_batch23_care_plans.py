"""Review batch 23: care-plan workflows and the fallback-retry sweep.

Each test failed before its fix:
- ``care_plan_missing`` / ``care_plan_review`` compared the server's UTC date,
  not her hospital's, so for hours at every week boundary the queue disagreed
  with her screen;
- a hospital with AI care plans switched off filled the sweep's retry slots
  with generic weeks it never retries, and other hospitals waited.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from momcare_platform.core.locations.models import Location
from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.modules.pregnancy.care_plans import sweep
from momcare_platform.modules.pregnancy.care_plans.models import CareWeek
from momcare_platform.modules.pregnancy.care_plans.tests.api.test_workflows import (  # noqa: F401 -- fixture
    desk,
    missing_list,
    review_list,
)
from momcare_platform.modules.pregnancy.care_plans.tests.conftest import MEDIUM

pytestmark = pytest.mark.django_db


def _zone_a_day_off_utc() -> str:
    """A real zone whose date today is not the UTC date: UTC+14 from 10:00 UTC,
    UTC-11 before 11:00 UTC -- one of them always is."""
    now = timezone.now()
    for name in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):
        if timezone.localtime(now, ZoneInfo(name)).date() != now.date():
            return name
    raise AssertionError("unreachable")


def test_the_workflows_use_her_hospitals_date(desk, make_patient, add_reading):  # noqa: F811
    zone = _zone_a_day_off_utc()
    patient = make_patient(desk.hospital)
    Location.objects.filter(pk=patient.location_id).update(timezone=zone)
    add_reading(patient, MEDIUM)
    her_today = timezone.localtime(timezone.now(), ZoneInfo(zone)).date()
    # This week, as her screen sees it: only her today.
    CareWeek.objects.filter(care_plan__pregnancy=patient.current_pregnancy).update(
        week_start=her_today, week_end=her_today
    )

    assert missing_list(desk) == set()
    assert review_list(desk) == {str(patient.id)}


def test_the_retry_sweep_skips_hospitals_with_ai_care_plans_off(desk, make_patient, add_reading, monkeypatch):  # noqa: F811
    # Switched off first: her week is then written as the generic fallback.
    ModuleRegistry.objects.create(
        organization=desk.hospital.org,
        module_key="ai_care_plans",
        display_name="AI weekly care plans",
        is_active=False,
    )
    patient = make_patient(desk.hospital)
    add_reading(patient, MEDIUM)
    assert CareWeek.objects.filter(care_plan__pregnancy=patient.current_pregnancy).exists()
    retried = []
    monkeypatch.setattr(sweep, "replan_current_week", lambda plan, **kwargs: retried.append(plan.pk))
    sweep._retry_fallback_weeks()
    assert retried == []
