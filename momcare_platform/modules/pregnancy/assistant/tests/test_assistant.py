"""Her AI assistant (docs/design/2026-12-21-patient-ai-assistant-design.md).

API-level on real Postgres. Every outgoing AI call is captured: the suite-wide
``conftest`` patch makes ``openrouter_client.generate`` return None, and each
test that wants an answer (or wants to prove there was NO call) patches it
again on top.
"""

from __future__ import annotations

import logging
from unittest.mock import patch

import httpx
import pytest
from django.conf import settings

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.ai.models import AIUsageEvent
from momcare_platform.core.ai.openrouter_client import generate as real_generate
from momcare_platform.core.ngo.tests.fixtures import MOTHER_PASSWORD as APP_MOTHER_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import PASSWORD as NGO_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import make_app_mother, make_ngo
from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.assistant import checks, screening, texts
from momcare_platform.modules.pregnancy.symptoms import catalogue

pytestmark = pytest.mark.django_db

STATUS = "/api/my-assistant/"
ASK = "/api/my-assistant/ask/"
GENERATE = "momcare_platform.core.ai.openrouter_client.generate"
QUESTION = "Which vegetables are good to eat in pregnancy?"


def consent(client, headers, status="granted"):
    response = client.put(
        "/api/my-consents/ai_assistant/", data={"status": status}, content_type="application/json", **headers
    )
    assert response.status_code == 200, response.content


def ask(client, headers, question=QUESTION, **extra):
    return client.post(ASK, data={"question": question, **extra}, content_type="application/json", **headers)


def no_ai_call(*_args, **_kwargs):
    raise AssertionError("the AI must not be called")


def switch_off(org, key="ai_assistant"):
    ModuleRegistry.objects.update_or_create(
        organization=org, module_key=key, defaults={"display_name": key, "is_active": False, "reason": "test"}
    )


def login(client, email, password):
    response = client.post(
        "/api/auth/login/", data={"email": email, "password": password}, content_type="application/json"
    )
    assert response.status_code == 200, response.content
    return {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}


@pytest.fixture
def her(client, clinic):
    consent(client, clinic.mother_auth)
    return clinic


# ── Consent ───────────────────────────────────────────────────────────────────


def test_never_asked_consent_is_409_and_no_ai_call(client, clinic):
    status = client.get(STATUS, **clinic.mother_auth).json()
    assert status["consent"] == "never_asked" and status["consent_purpose"] == "ai_assistant"
    with patch(GENERATE, side_effect=no_ai_call):
        response = ask(client, clinic.mother_auth)
    assert response.status_code == 409
    assert response.json()["code"] == "consent_required" and response.json()["consent_purpose"] == "ai_assistant"


def test_withdrawn_consent_is_409_and_no_ai_call(client, clinic):
    consent(client, clinic.mother_auth, "granted")
    consent(client, clinic.mother_auth, "withdrawn")
    assert client.get(STATUS, **clinic.mother_auth).json()["consent"] == "withdrawn"
    with patch(GENERATE, side_effect=no_ai_call):
        response = ask(client, clinic.mother_auth)
    assert response.status_code == 409 and response.json()["code"] == "consent_required"


def test_a_refused_question_does_not_use_her_allowance(client, clinic):
    ask(client, clinic.mother_auth)  # 409, no consent
    assert client.get(STATUS, **clinic.mother_auth).json()["questions_left_today"] == 3


# ── Feature switch ────────────────────────────────────────────────────────────


def test_switched_off_at_her_hospital_is_403(client, her):
    switch_off(her.a.org)
    with patch(GENERATE, side_effect=no_ai_call):
        response = ask(client, her.mother_auth)
    assert response.status_code == 403
    assert response.json()["code"] == "feature_disabled" and response.json()["feature"] == "ai_assistant"
    # Her status stays readable and says so.
    assert client.get(STATUS, **her.mother_auth).json()["enabled"] is False
    # Her /auth/me and /my-home carry the key.
    assert client.get("/api/auth/me/", **her.mother_auth).json()["features"]["ai_assistant"] is False
    assert client.get("/api/my-home/", **her.mother_auth).json()["features"]["ai_assistant"] is False


def test_staff_me_is_not_given_the_key(client, clinic):
    assert "features" not in client.get("/api/auth/me/", **clinic.provider_auth).json()


def test_before_enrolment_she_is_refused_whatever_the_app_wide_list_says(client, settings):
    """The owner's fixed rule (21 Dec 2026): never before a hospital enrols
    her -- even with the key in the app-wide rollout list."""
    make_app_mother("early@app.test")
    headers = login(client, "early@app.test", APP_MOTHER_PASSWORD)
    consent(client, headers)
    for listed in ([], ["ai_assistant"]):
        settings.MOMCARE_APP_FEATURES_ENABLED = listed
        with patch(GENERATE, side_effect=no_ai_call):
            refused = ask(client, headers)
        assert refused.status_code == 403
        assert refused.json()["code"] == "enrolment_required"
        state = client.get(STATUS, **headers).json()
        assert state["enabled"] is False and state["enrolled"] is False


def test_her_status_says_she_is_enrolled(client, her):
    state = client.get(STATUS, **her.mother_auth).json()
    assert state["enrolled"] is True and state["enabled"] is True


# ── Who may ask ───────────────────────────────────────────────────────────────


def test_staff_accounts_are_refused(client, her):
    for headers in (her.provider_auth, her.nurse_auth, her.admin_auth):
        with patch(GENERATE, side_effect=no_ai_call):
            assert ask(client, headers).status_code == 403
        assert client.get(STATUS, **headers).status_code == 403


def test_family_and_ngo_accounts_are_refused(client, db):
    User.objects.create_user(
        email="brother@family.test",
        password=DEFAULT_PASSWORD,
        first_name="Ali",
        last_name="Khan",
        role=Role.objects.get(code=settings.ROLE_FAMILY_MEMBER),
        is_email_verified=True,
    )
    ngo = make_ngo()
    for headers in (
        login(client, "brother@family.test", DEFAULT_PASSWORD),
        login(client, ngo.admin.email, NGO_PASSWORD),
    ):
        with patch(GENERATE, side_effect=no_ai_call):
            assert ask(client, headers).status_code == 403
        assert client.get(STATUS, **headers).status_code == 403


# ── Allowance ─────────────────────────────────────────────────────────────────


def _plus_day(settings):
    """Her free day as large as Plus, for tests about something else."""
    rates = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    settings.REST_FRAMEWORK = {
        **settings.REST_FRAMEWORK,
        "DEFAULT_THROTTLE_RATES": {**rates, "assistant": "30/day"},
    }


def test_the_fourth_question_in_a_day_is_refused_with_her_plan(client, her):
    assert client.get(STATUS, **her.mother_auth).json()["questions_left_today"] == 3
    with patch(GENERATE, return_value="Fruit and vegetables."):
        for number in range(3):
            assert ask(client, her.mother_auth).status_code == 200, number
    status = client.get(STATUS, **her.mother_auth).json()
    assert status["questions_left_today"] == 0 and status["resets_at"]
    with patch(GENERATE, side_effect=no_ai_call):
        response = ask(client, her.mother_auth)
    assert response.status_code == 429
    body = response.json()
    assert body["code"] == "daily_limit_reached" and body["feature"] == "assistant"
    assert (body["plan"], body["limit"], body["plus_limit"]) == ("free", 3, 30)
    assert 86000 < int(response["Retry-After"]) <= 86400


def test_the_sixth_question_in_a_minute_is_429(client, her, settings):
    _plus_day(settings)
    with patch(GENERATE, return_value="Fruit and vegetables."):
        for _ in range(5):
            assert ask(client, her.mother_auth).status_code == 200
        response = ask(client, her.mother_auth)
    assert response.status_code == 429 and response.json().get("code") != "daily_limit_reached"
    # The refused one was not counted against her day.
    assert client.get(STATUS, **her.mother_auth).json()["questions_left_today"] == 25


def test_status_counts_down_her_questions(client, her):
    body = client.get(STATUS, **her.mother_auth).json()
    assert body["questions_left_today"] == 3 and body["daily_limit"] == 3 and body["enabled"] is True
    assert body["plan"] == "free" and body["resets_at"] is None
    assert body["consent"] == "granted" and body["max_question_length"] == 500
    assert body["disclaimer"] == texts.DISCLAIMER["en"]
    with patch(GENERATE, return_value="Fruit and vegetables."):
        ask(client, her.mother_auth)
        ask(client, her.mother_auth)
    assert client.get(STATUS, **her.mother_auth).json()["questions_left_today"] == 1
    assert client.get(STATUS + "?language=ur", **her.mother_auth).json()["disclaimer"] == texts.DISCLAIMER["ur"]


def test_a_question_the_assistant_could_not_answer_is_given_back(client, her):
    with patch(GENERATE, return_value=None):
        assert ask(client, her.mother_auth).json()["kind"] == "unavailable"
    assert client.get(STATUS, **her.mother_auth).json()["questions_left_today"] == 3


@pytest.mark.parametrize(("question", "kind"), [("I am bleeding", "danger_sign"), ("I want to end my life", "crisis")])
def test_danger_and_crisis_are_answered_after_her_day_is_used_and_never_counted(client, her, question, kind):
    with patch(GENERATE, return_value="Fruit and vegetables."):
        ask(client, her.mother_auth)
        ask(client, her.mother_auth, question=question)
        assert client.get(STATUS, **her.mother_auth).json()["questions_left_today"] == 2
        ask(client, her.mother_auth)
        ask(client, her.mother_auth)
        assert ask(client, her.mother_auth).status_code == 429
    with patch(GENERATE, side_effect=no_ai_call):
        for _ in range(6):  # not held by the 5-a-minute limit either
            response = ask(client, her.mother_auth, question=question)
            assert response.status_code == 200 and response.json()["kind"] == kind


def test_a_question_over_500_characters_is_400(client, her):
    with patch(GENERATE, side_effect=no_ai_call):
        response = ask(client, her.mother_auth, question="a" * 501)
    assert response.status_code == 400
    assert client.get(STATUS, **her.mother_auth).json()["questions_left_today"] == 3


# ── Danger signs and crisis: no AI call ───────────────────────────────────────


@pytest.mark.parametrize("sign", catalogue.DANGER_SIGNS, ids=lambda sign: sign.code)
def test_each_danger_sign_label_is_answered_without_the_ai(client, her, sign):
    with patch(GENERATE, side_effect=no_ai_call):
        response = ask(client, her.mother_auth, question=f"I have this: {sign.label_en}. What should I do?")
    assert response.status_code == 200
    body = response.json()
    assert body["kind"] == "danger_sign"
    assert sign.code in [row["code"] for row in body["danger_signs"]]
    assert "has been told" not in body["answer"] and body["disclaimer"]


@pytest.mark.parametrize("sign", catalogue.DANGER_SIGNS, ids=lambda sign: sign.code)
def test_each_danger_sign_urdu_label_matches(sign):
    assert sign.code in screening.danger_signs(f"مجھے {sign.label_ur} ہے")
    assert sign.code in screening.danger_signs(sign.label_en.upper())


@pytest.mark.parametrize(
    "question",
    [
        "Sometimes I want to kill myself",
        "I have been thinking about suicide",
        "I don't want to live anymore",
        "میں خودکشی کے بارے میں سوچتی ہوں",
        "mera dil karta hai khudkushi kar loon",
    ],
)
def test_self_harm_words_get_the_crisis_text_without_the_ai(client, her, question):
    with patch(GENERATE, side_effect=no_ai_call):
        response = ask(client, her.mother_auth, question=question)
    assert response.status_code == 200
    body = response.json()
    assert body["kind"] == "crisis"
    assert body["answer"] == texts.CRISIS[body["language"]]
    # No helplines are seeded; her hospital is named.
    assert body["help"]["helplines"] is None
    assert body["help"]["hospital"]["name"] == her.a.org.name


def test_crisis_comes_before_a_danger_sign(client, her):
    with patch(GENERATE, side_effect=no_ai_call):
        body = ask(client, her.mother_auth, question="I am bleeding and I want to end my life").json()
    assert body["kind"] == "crisis" and "vaginal_bleeding" in [row["code"] for row in body["danger_signs"]]


# ── What is sent ──────────────────────────────────────────────────────────────


def test_the_prompt_holds_no_name_email_phone_or_national_id(client, her):
    question = (
        "My name is Ayesha Khan, call me on 0300-1234567 or +92 300 765 4321, email ayesha@example.com, "
        "my CNIC is 35202-1234567-1. Is walking every day good for me?"
    )
    with patch(GENERATE, return_value="Gentle walking is usually good in pregnancy.") as call:
        response = ask(client, her.mother_auth, question=question)
    assert response.status_code == 200 and response.json()["kind"] == "answer"
    prompt = call.call_args.args[0]
    for leaked in (
        "Ayesha",
        "Khan",
        "0300",
        "1234567",
        "765 4321",
        "ayesha@example.com",
        "35202",
        "mother@clinic.test",
        her.a.org.name,
    ):
        assert leaked not in prompt, leaked
    assert "[removed]" in prompt and "Is walking every day good for me?" in prompt
    # Her phase and week, numbers only.
    assert "Phase: antenatal." in prompt and "Pregnancy week: 20." in prompt
    assert call.call_args.kwargs["model"] == settings.MOMCARE_ASSISTANT_MODEL
    assert call.call_args.kwargs["timeout"] == 15.0


def test_an_answer_is_metered_without_text(client, her, django_capture_on_commit_callbacks):
    def answer(prompt, **kwargs):
        from momcare_platform.core.ai.usage import note_call  # noqa: PLC0415

        note_call(model=kwargs["model"], ok=True, status_code=200, usage={"total_tokens": 42}, latency_ms=5)
        return "Fruit and vegetables."

    with patch(GENERATE, side_effect=answer), django_capture_on_commit_callbacks(execute=True):
        body = ask(client, her.mother_auth).json()
    assert body == {
        "kind": "answer",
        "answer": "Fruit and vegetables.",
        "language": "en",
        "disclaimer": texts.DISCLAIMER["en"],
    }
    row = AIUsageEvent.objects.get()
    assert row.feature == "assistant" and row.organization_id == her.a.org.pk and row.total_tokens == 42


# ── Answer checks ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "reply",
    [
        "You can take 500 mg of paracetamol.",
        "Take 2 tablets a day.",
        "Most women take 400 mcg of folic acid.",
        "روزانہ 2 گولیاں لیں۔",
        "You have pre-eclampsia, see a doctor.",
        "It sounds like you have an infection.",
        "You are suffering from anaemia.",
    ],
)
def test_a_dose_or_a_diagnosis_in_the_answer_is_not_answered(client, her, reply):
    with patch(GENERATE, return_value=reply):
        body = ask(client, her.mother_auth).json()
    assert body["kind"] == "not_answered" and body["answer"] == texts.NOT_ANSWERED["en"]


def test_the_urgent_token_becomes_a_danger_sign_without_codes(client, her):
    with patch(GENERATE, return_value=checks.URGENT_TOKEN):
        body = ask(client, her.mother_auth).json()
    assert body["kind"] == "danger_sign" and body["danger_signs"] == [] and body["answer"] == texts.URGENT["en"]


def test_a_long_answer_is_cut(client, her):
    with patch(GENERATE, return_value="Eat well. " * 400):
        body = ask(client, her.mother_auth).json()
    assert body["kind"] == "answer" and len(body["answer"]) <= checks.MAX_ANSWER_CHARS


# ── Unavailable, never a 500 ──────────────────────────────────────────────────


def test_provider_down_is_unavailable_with_200(client, her, settings, caplog, django_capture_on_commit_callbacks):
    settings.OPENROUTER_API_KEY = "test-key-not-real"
    with (
        patch(GENERATE, real_generate),
        patch("httpx.post", side_effect=httpx.ConnectError("down")),
        caplog.at_level(logging.DEBUG),
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = ask(client, her.mother_auth, question="Is it safe to drink green tea twice a day?")
    assert response.status_code == 200
    assert response.json()["kind"] == "unavailable" and response.json()["answer"] == texts.UNAVAILABLE["en"]
    # The failed attempt is metered (numbers only) and nothing logged her words.
    row = AIUsageEvent.objects.get()
    assert row.feature == "assistant" and row.ok is False
    assert "green tea" not in caplog.text


def test_no_api_key_is_unavailable_with_200(client, her, settings):
    settings.OPENROUTER_API_KEY = ""
    with patch(GENERATE, real_generate), patch("httpx.post", side_effect=no_ai_call):
        response = ask(client, her.mother_auth)
    assert response.status_code == 200 and response.json()["kind"] == "unavailable"


def test_an_urdu_question_gets_the_urdu_texts(client, her):
    response = ask(client, her.mother_auth, question="حمل میں کون سی سبزیاں کھانی چاہئیں؟")
    body = response.json()
    assert response.status_code == 200 and body["kind"] == "unavailable" and body["language"] == "ur"
    assert body["answer"] == texts.UNAVAILABLE["ur"] and body["disclaimer"] == texts.DISCLAIMER["ur"]
    with patch(GENERATE, return_value="روزانہ 2 گولیاں لیں۔"):
        refused = ask(client, her.mother_auth, question="حمل میں کون سی سبزیاں کھانی چاہئیں؟").json()
    assert refused["kind"] == "not_answered" and refused["answer"] == texts.NOT_ANSWERED["ur"]
    with patch(GENERATE, side_effect=no_ai_call):
        sign = ask(client, her.mother_auth, question="مجھے بخار ہے").json()
    assert sign["kind"] == "danger_sign" and sign["danger_signs"][0]["label"] == "بخار"


def test_language_may_be_chosen(client, her):
    body = ask(client, her.mother_auth, question=QUESTION, language="ur").json()
    assert body["language"] == "ur" and body["answer"] == texts.UNAVAILABLE["ur"]


def test_the_ask_has_a_fixed_query_count(client, her, django_assert_max_num_queries):
    with patch(GENERATE, return_value="Fruit and vegetables."), django_assert_max_num_queries(24):
        assert ask(client, her.mother_auth).status_code == 200


# ── Pure checks ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "If you have an infection, your care team can help.",
        "Drink plenty of water and rest.",
        "Most women gain weight steadily in week 24.",
        "When you have pain, ask your care team.",
    ],
)
def test_ordinary_answers_pass_the_checks(text):
    checked = checks.check_answer(text)
    assert checked is not None and checked.kind == "answer"


def test_identifiers_are_stripped_in_every_form():
    stripped = screening.strip_identifiers("id ٣٥٢٠٢–١٢٣٤٥٦٧–١ phone 0300.444.5556 mail a.b@x.pk", names=("Sana",))
    assert stripped.count("[removed]") == 3 and "x.pk" not in stripped and "5556" not in stripped
    assert screening.strip_identifiers("I am Sana, 24 weeks", names=("Sana",)) == "I am [removed], 24 weeks"
    assert screening.strip_identifiers("My BP was 120/80") == "My BP was 120/80"


def test_language_is_read_from_the_script():
    assert screening.detect_language("کیا میں چائے پی سکتی ہوں؟") == "ur"
    assert screening.detect_language("kya main chai pi sakti hoon?") == "en"
