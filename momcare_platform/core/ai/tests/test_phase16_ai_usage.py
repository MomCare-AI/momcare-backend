"""AI usage recording (Phase 16, design A3/X11): one row per provider call,
attributed to a feature and a hospital, holding numbers only -- never the
prompt and never the answer. External HTTP is mocked (``httpx.post``)."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

import httpx
import pytest

from momcare_platform.core.ai import openrouter_client
from momcare_platform.core.ai.models import AIUsageEvent
from momcare_platform.core.ai.usage import ai_usage, bind_context
from momcare_platform.core.common.rls import bypass_rls

pytestmark = pytest.mark.django_db

# The real client functions, taken before the suite-wide autouse fixture
# (momcare_platform/conftest.py) replaces them with mocks: these tests mock
# one level lower, at httpx.post, so the client's own recording runs.
REAL_GENERATE = openrouter_client.generate
REAL_GENERATE_RESEARCHED = openrouter_client.generate_researched


@pytest.fixture(autouse=True)
def _real_client():
    with (
        patch("momcare_platform.core.ai.openrouter_client.generate", REAL_GENERATE),
        patch("momcare_platform.core.ai.openrouter_client.generate_researched", REAL_GENERATE_RESEARCHED),
    ):
        yield


PROMPT = "Summarise Ayesha Bibi's readings: BP 150/95 on 3 Dec."
ANSWER = "Ayesha's blood pressure is raised; review today."
USAGE = {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150, "cost": 0.000042}


def _response(status=200, payload=None):
    request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    return httpx.Response(status, json=payload or {}, request=request)


def ok_payload(content=ANSWER, usage=USAGE):
    body = {"choices": [{"message": {"content": content}}]}
    if usage is not None:
        body["usage"] = usage
    return body


def rows():
    with bypass_rls():
        return list(AIUsageEvent.objects.order_by("created_at"))


def test_one_call_one_row_with_the_providers_numbers_and_no_text(
    settings, make_hospital, django_capture_on_commit_callbacks
):
    settings.OPENROUTER_API_KEY = "test-key"
    hospital = make_hospital("Usage Hospital")
    with django_capture_on_commit_callbacks(execute=True):
        with patch("httpx.post", return_value=_response(200, ok_payload())) as post:
            with ai_usage(AIUsageEvent.FEATURE_SUMMARY, organization_id=hospital.org.pk):
                assert (
                    openrouter_client.generate(PROMPT, model="google/gemini-2.5-flash-lite", max_tokens=50) == ANSWER
                )
    # Usage accounting asked for, so the provider reports the cost.
    assert post.call_args.kwargs["json"]["usage"] == {"include": True}
    (row,) = rows()
    assert row.feature == "summary" and row.organization_id == hospital.org.pk
    assert row.model == "google/gemini-2.5-flash-lite" and row.ok is True and row.status_code == 200
    assert (row.prompt_tokens, row.completion_tokens, row.total_tokens) == (120, 30, 150)
    assert row.cost == Decimal("0.000042")
    assert row.latency_ms is not None and row.latency_ms >= 0
    # Never the prompt or the answer, in any column.
    stored = " ".join(str(getattr(row, f.attname)) for f in AIUsageEvent._meta.concrete_fields)
    for text in (PROMPT, ANSWER, "Ayesha", "150/95"):
        assert text not in stored


def test_a_failed_call_is_a_row_too_and_no_cost_is_invented(settings, django_capture_on_commit_callbacks):
    settings.OPENROUTER_API_KEY = "test-key"
    with django_capture_on_commit_callbacks(execute=True):
        with patch("httpx.post", return_value=_response(401, {"error": "bad key"})):
            with ai_usage(AIUsageEvent.FEATURE_NOTE_ENHANCE):
                assert openrouter_client.generate(PROMPT, model="m", max_tokens=50) is None
        with patch("httpx.post", return_value=_response(200, ok_payload(usage=None))):
            with ai_usage(AIUsageEvent.FEATURE_NOTE_ENHANCE):
                openrouter_client.generate(PROMPT, model="m", max_tokens=50)
    failed, unpriced = rows()
    assert failed.ok is False and failed.status_code == 401 and failed.organization_id is None
    assert unpriced.ok is True and unpriced.cost is None and unpriced.total_tokens is None


def test_no_key_means_no_call_and_no_row(settings, django_capture_on_commit_callbacks):
    settings.OPENROUTER_API_KEY = ""
    with django_capture_on_commit_callbacks(execute=True), ai_usage(AIUsageEvent.FEATURE_SUMMARY):
        assert openrouter_client.generate(PROMPT, model="m", max_tokens=50) is None
    assert rows() == []


def test_a_call_outside_any_block_is_recorded_as_unattributed(settings, django_capture_on_commit_callbacks):
    settings.OPENROUTER_API_KEY = "test-key"
    with django_capture_on_commit_callbacks(execute=True):
        with patch("httpx.post", return_value=_response(200, ok_payload())):
            openrouter_client.generate(PROMPT, model="m", max_tokens=50)
    (row,) = rows()
    assert row.feature == "unattributed"


def test_web_search_calls_are_recorded_as_the_research_variant(settings, django_capture_on_commit_callbacks):
    settings.OPENROUTER_API_KEY = "test-key"
    with django_capture_on_commit_callbacks(execute=True):
        with patch("httpx.post", return_value=_response(200, ok_payload("{}"))):
            with ai_usage(AIUsageEvent.FEATURE_CARE_PLAN):
                openrouter_client.generate_researched(PROMPT, model="m", max_tokens=50)
                openrouter_client.generate_researched(PROMPT, model="m", max_tokens=50, web_search=False)
    assert [r.feature for r in rows()] == ["care_plan_research", "care_plan"]


def test_worker_threads_record_under_the_callers_block(settings, django_capture_on_commit_callbacks):
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    settings.OPENROUTER_API_KEY = "test-key"

    def call():
        return openrouter_client.generate(PROMPT, model="m", max_tokens=50)

    with django_capture_on_commit_callbacks(execute=True):
        with patch("httpx.post", return_value=_response(200, ok_payload())):
            with ai_usage(AIUsageEvent.FEATURE_CARE_PLAN, organization_id=None):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(bind_context(call)) for _ in range(2)]
                    assert [f.result() for f in futures] == [ANSWER, ANSWER]
    assert [r.feature for r in rows()] == ["care_plan", "care_plan"]


def test_the_patient_summary_is_attributed_to_her_hospital(
    settings, make_hospital, django_capture_on_commit_callbacks
):
    from momcare_platform.core.ai.services import generate_patient_summary  # noqa: PLC0415
    from momcare_platform.core.patients.services import onboard_patient  # noqa: PLC0415

    settings.OPENROUTER_API_KEY = "test-key"
    hospital = make_hospital("Summary Usage Hospital")
    with patch("momcare_platform.core.ai.openrouter_client.generate", return_value=None):
        patient = onboard_patient(organization=hospital.org, patient_data={"first_name": "Rabia", "last_name": "Khan"})
    with django_capture_on_commit_callbacks(execute=True):
        with patch("httpx.post", return_value=_response(200, ok_payload("A short summary."))):
            assert generate_patient_summary(patient) is True
    assert {(r.feature, r.organization_id) for r in rows()} == {("summary", hospital.org.pk)}


def test_a_rolled_back_request_writes_no_row(settings, db):
    """Written on commit: a transaction that rolls back undercounts (accepted)."""
    from django.db import transaction  # noqa: PLC0415

    settings.OPENROUTER_API_KEY = "test-key"
    with patch("httpx.post", return_value=_response(200, ok_payload())):
        try:
            with transaction.atomic(), ai_usage(AIUsageEvent.FEATURE_SUMMARY):
                openrouter_client.generate(PROMPT, model="m", max_tokens=50)
                raise RuntimeError("the request failed")
        except RuntimeError:
            pass
    assert rows() == []


@pytest.mark.parametrize("content", [[{"type": "text", "text": "parts"}], None, 42])
def test_an_answer_that_is_not_text_is_no_answer(settings, content):
    """``.strip()`` on a list of parts 500'd the template console (12 Dec 2026)."""
    settings.OPENROUTER_API_KEY = "test-key"
    with patch("httpx.post", return_value=_response(200, ok_payload(content=content))):
        assert openrouter_client.generate(PROMPT, model="m", max_tokens=50) is None
