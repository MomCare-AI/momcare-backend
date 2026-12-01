"""Phase 0 baseline repair: the AI outage of Nov 2026 must not be able to hide again.

- the refresh command reports failed AI calls instead of counting them as successes;
- every real OpenRouter call records its outcome, and /health/ shows it;
- the stored model id that OpenRouter retired is replaced, and only that id.
"""

import importlib
from unittest.mock import patch

import httpx
import pytest
from django.apps import apps as django_apps
from django.core.cache import cache
from django.core.management import call_command

from momcare_platform.core.ai.models import AIProviderConfig, AISummary
from momcare_platform.core.ai.openrouter_client import LAST_CALL_CACHE_KEY, generate, last_call_outcome
from momcare_platform.core.patients.services import onboard_patient

pytestmark = pytest.mark.django_db


def _response(status_code, json_data):
    request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    return httpx.Response(status_code, json=json_data, request=request)


@pytest.fixture(autouse=True)
def _clear_last_call():
    cache.delete(LAST_CALL_CACHE_KEY)
    yield
    cache.delete(LAST_CALL_CACHE_KEY)


def test_refresh_command_counts_a_failed_ai_call_as_failed_not_refreshed(make_hospital, settings, capsys):
    settings.MOMCARE_AI_SUMMARY_REFRESH_HOURS = 4
    hospital = make_hospital("Honest Count Hospital")
    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value=None):
        patient = onboard_patient(organization=hospital.org, patient_data={"first_name": "Hina", "last_name": "Raza"})

        call_command("refresh_ai_summaries")

    captured = capsys.readouterr()
    assert "Refreshed 0 AI summary(ies); 1 failed." in captured.err
    assert not AISummary.objects.filter(patient=patient).exists()


def test_refresh_command_reports_successes_on_stdout(make_hospital, settings, capsys):
    settings.MOMCARE_AI_SUMMARY_REFRESH_HOURS = 4
    hospital = make_hospital("Honest Success Hospital")
    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value=None):
        onboard_patient(organization=hospital.org, patient_data={"first_name": "Rabia", "last_name": "Khan"})
    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value="A summary."):
        call_command("refresh_ai_summaries")

    assert "Refreshed 1 AI summary(ies); 0 failed." in capsys.readouterr().out


def test_a_rejected_call_is_recorded_with_its_status_code(settings):
    settings.OPENROUTER_API_KEY = "test-key"
    with patch("httpx.post", return_value=_response(401, {"error": "bad key"})):
        assert generate("prompt", model="google/gemini-2.5-flash", max_tokens=50) is None

    outcome = last_call_outcome()
    assert outcome is not None
    assert outcome["ok"] is False
    assert outcome["status_code"] == 401


def test_a_successful_call_is_recorded_as_ok(settings):
    settings.OPENROUTER_API_KEY = "test-key"
    payload = {"choices": [{"message": {"content": "Fine."}}]}
    with patch("httpx.post", return_value=_response(200, payload)):
        assert generate("prompt", model="google/gemini-2.5-flash", max_tokens=50) == "Fine."

    outcome = last_call_outcome()
    assert outcome is not None
    assert outcome["ok"] is True


def test_health_shows_the_ai_provider_failing_without_failing_readiness(client, settings):
    settings.OPENROUTER_API_KEY = "test-key"
    with patch("httpx.post", return_value=_response(401, {"error": "bad key"})):
        generate("prompt", model="google/gemini-2.5-flash", max_tokens=50)

    response = client.get("/health/")

    assert response.status_code == 200
    body = response.json()
    assert body["database"] == "ok"
    assert body["ai_provider"]["configured"] is True
    assert body["ai_provider"]["last_call"] == "failed"
    assert body["ai_provider"]["last_status_code"] == 401


def test_health_says_unknown_before_any_ai_call(client, settings):
    settings.OPENROUTER_API_KEY = ""

    body = client.get("/health/").json()

    assert body["ai_provider"] == {"configured": False, "last_call": "unknown", "last_call_at": None}


def test_migration_replaces_only_the_retired_model_id():
    migration = importlib.import_module("momcare_platform.core.ai.migrations.0015_replace_retired_default_model")
    config, _ = AIProviderConfig.objects.get_or_create(singleton_id=1, defaults={"current_model": "x"})

    config.current_model = "google/gemini-2.0-flash-001"
    config.save()
    migration.replace_retired_model(django_apps, None)
    config.refresh_from_db()
    assert config.current_model == "google/gemini-2.5-flash"

    config.current_model = "google/gemini-2.5-flash-lite"
    config.save()
    migration.replace_retired_model(django_apps, None)
    config.refresh_from_db()
    assert config.current_model == "google/gemini-2.5-flash-lite"
