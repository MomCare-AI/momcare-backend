"""GET /api/reports/population-insight/ (MC-041): the clinician's own patients
only, aggregates only to the AI provider, cached daily, statistics fallback."""

from __future__ import annotations

import re
from unittest.mock import patch

import pytest

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.reports.insight import population_stats
from momcare_platform.modules.pregnancy.reports.models import PopulationInsight
from momcare_platform.modules.pregnancy.reports.tasks import population_insight_task
from momcare_platform.modules.pregnancy.reports.tests.conftest import get

pytestmark = pytest.mark.django_db
URL = "/api/reports/population-insight/"
GENERATE = "momcare_platform.core.ai.openrouter_client.generate"
UUID_RE = re.compile(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}", re.I)


def test_statistics_fallback_without_ai(client, hospital):
    response = get(client, URL, hospital.provider_auth)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "ready"
    assert body["source"] == "statistics"
    assert body["content"].startswith("You have 2 active patients")
    assert body["stats"]["patients"] == 2  # her own two, not the North Wing mother
    assert body["stats"]["current_risk"]["high"] == 1


def test_ai_receives_aggregates_only(client, hospital):
    with patch(GENERATE, return_value="Two patients; one is high risk.") as generate:
        body = get(client, URL, hospital.provider_auth).json()
    assert body["source"] == "ai"
    assert body["content"] == "Two patients; one is high risk."
    prompt = generate.call_args.args[0]
    for patient in (hospital.first, hospital.second, hospital.third):
        for value in (patient.first_name, patient.last_name, str(patient.pk), patient.phone or "-none-"):
            assert value not in prompt
        if patient.date_of_birth:
            assert patient.date_of_birth.isoformat() not in prompt
    assert hospital.provider.email not in prompt
    assert hospital.a.org.name not in prompt
    assert not UUID_RE.search(prompt)
    assert '"patients": 2' in prompt


def test_cached_for_the_day(client, hospital):
    with patch(GENERATE, return_value="First answer.") as generate:
        get(client, URL, hospital.provider_auth)
        again = get(client, URL, hospital.provider_auth).json()
    assert again["content"] == "First answer."
    assert generate.call_count == 1
    assert PopulationInsight.objects.filter(user=hospital.provider).count() == 1


def test_each_clinician_has_her_own(client, hospital):
    get(client, URL, hospital.provider_auth)
    other = get(client, URL, hospital.b_provider_auth).json()
    assert other["stats"]["patients"] == 1
    nurse = get(client, URL, hospital.nurse_auth).json()
    assert nurse["stats"]["patients"] == 0
    assert nurse["content"] == "You have no active patients on your care team today."
    assert PopulationInsight.objects.filter(user=hospital.provider).count() == 1


@pytest.mark.parametrize("who", ["admin_auth", "mother_auth"])
def test_refused_to_non_clinicians(client, hospital, who):
    assert get(client, URL, getattr(hospital, who)).status_code == 403


def test_worker_task_fills_a_pending_insight(client, hospital):
    with bypass_rls():
        insight = PopulationInsight.objects.create(
            organization=hospital.a.org, user=hospital.care_manager, day="2026-12-01"
        )
    population_insight_task(str(insight.pk))
    insight.refresh_from_db()
    assert insight.status == PopulationInsight.STATUS_READY
    assert insight.stats["patients"] == 2


def test_stats_never_cross_hospitals(hospital):
    stats = population_stats(hospital.b_provider)
    assert stats["patients"] == 1
    assert stats["alerts_last_7_days"]["total"] == 1
