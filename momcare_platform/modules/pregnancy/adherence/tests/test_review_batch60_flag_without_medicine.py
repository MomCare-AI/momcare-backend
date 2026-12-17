"""Review batch 60: a missed-medicines flag closes once nothing is left to take.

Failed before the fix: only a taken dose cleared the flag, so after her care
team stopped the medicine (or its course ended) she could never confirm one,
and she stayed on ``care_activity=medication_missed`` and in the KPI until
the episode was discharged.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.adherence import services
from momcare_platform.modules.pregnancy.adherence.models import MedicationMissedFlag, MedicationSchedule
from momcare_platform.modules.pregnancy.adherence.tests.test_adherence import (  # noqa: F401
    medication,
    plan,
    schedule_url,
)
from momcare_platform.modules.pregnancy.shared import local_today

pytestmark = pytest.mark.django_db


def _flagged(clinic, medication):  # noqa: F811
    today = local_today(clinic.pregnancy)
    services.save_schedule(
        medication, times=["08:00"], start_date=today - timedelta(days=3), end_date=None, by=clinic.provider
    )
    assert services.evaluate_missed(clinic.pregnancy, today=today) is not None
    return today


def _listed(client, clinic):
    return client.get("/api/patients/?care_activity=medication_missed", **clinic.nurse_auth).json()["count"]


def test_stopping_her_only_medicine_closes_the_flag(client, clinic, medication):  # noqa: F811
    _flagged(clinic, medication)
    assert _listed(client, clinic) == 1
    assert client.delete(schedule_url(medication), **clinic.provider_auth).status_code == 204
    assert not MedicationMissedFlag.objects.filter(cleared_at__isnull=True).exists()
    assert _listed(client, clinic) == 0
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.nurse_auth).json()
    assert kpis["care_activities"]["medication_missed"] == 0


def test_the_sweep_closes_a_flag_whose_course_has_ended(client, clinic, medication):  # noqa: F811
    today = _flagged(clinic, medication)
    MedicationSchedule.objects.filter(medication=medication).update(end_date=today - timedelta(days=2))
    with bypass_rls():
        services.sweep_missed()
    assert _listed(client, clinic) == 0


def test_a_medicine_still_running_keeps_the_flag(client, clinic, medication):  # noqa: F811
    today = _flagged(clinic, medication)
    # Ended yesterday: yesterday's dose can still be confirmed taken.
    MedicationSchedule.objects.filter(medication=medication).update(end_date=today - timedelta(days=1))
    with bypass_rls():
        services.sweep_missed()
    assert _listed(client, clinic) == 1
