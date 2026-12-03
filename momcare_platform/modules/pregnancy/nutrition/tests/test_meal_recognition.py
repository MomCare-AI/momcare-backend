"""Meal-photo recognition with a nutrition total (Phase 14, MC-020).

API-level against real Postgres; only OpenRouter's HTTP is mocked (at
``httpx.post`` in the client). The vision model names foods and grams; every
nutrient must come from the food tables."""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

import httpx
import pytest
from django.test import override_settings

from momcare_platform.core.media.tests.fixtures import consent as storage_consent
from momcare_platform.core.media.tests.helpers import png_bytes, upload
from momcare_platform.core.patients.consents import record_consent
from momcare_platform.core.patients.models import CONSENT_AI_MEAL_RECOGNITION, CONSENT_GRANTED, CONSENT_WITHDRAWN
from momcare_platform.modules.pregnancy.nutrition import dish_table, food_table, recognition
from momcare_platform.modules.pregnancy.nutrition.models import MealEntry, MealPhoto

pytestmark = pytest.mark.django_db

PHOTOS = "/api/my-nutrition/photos/"
CLIENT_POST = "momcare_platform.core.ai.openrouter_client.httpx.post"
ROWS = {row["code"]: row for row in food_table.FOODS}
LENTILS = ROWS["lentils_cooked"]["per_100g"]
DISHES = {row["code"]: row for row in dish_table.DISHES}
ROTI = DISHES["ASC096"]["per_100g"]  # INDB chapati/roti: the dish table answers first
BIRYANI = DISHES["ASC122"]["per_100g"]  # INDB mutton biryani, the nearest recipe for chicken biryani
VISION = override_settings(
    MOMCARE_MEAL_RECOGNITION_ENGINE="ai_vision",
    OPENROUTER_API_KEY="test-openrouter-key",
    MOMCARE_MEAL_VISION_MODEL="google/gemini-2.5-flash",
)

# A realistic answer -- with the nutrient numbers we told it not to give, which
# must be ignored.
AI_ANSWER = {
    "items": [
        {"name": "lentils", "estimated_grams": 200, "confidence": 0.86, "calories": 9999, "iron_mg": 999},
        {"name": "chapati", "estimated_grams": 80, "confidence": 0.9, "nutrients": {"energy_kcal": 5000}},
        {"name": "chicken biryani", "estimated_grams": 250, "confidence": 0.55},
        {"name": "unknown", "estimated_grams": 30, "confidence": 0.2},
    ]
}


def ai_response(content, status=200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = {"choices": [{"message": {"role": "assistant", "content": content}}]}
    if status >= 400:
        response.raise_for_status.side_effect = httpx.HTTPStatusError("x", request=MagicMock(), response=response)
    else:
        response.raise_for_status.return_value = None
    return response


def allow_ai(clinic, status=CONSENT_GRANTED):
    record_consent(
        purpose=CONSENT_AI_MEAL_RECOGNITION,
        status=status,
        recorded_by=clinic.patient.user,
        recorded_via="patient_app",
        user=clinic.patient.user,
    )


def send_photo(client, clinic, **extra):
    return client.post(PHOTOS, {"file": upload(png_bytes(text="plate")), **extra}, **clinic.mother_auth)


def post(client, url, auth, body):
    return client.post(url, data=body, content_type="application/json", **auth)


def expected(per_100g, grams, field):
    return float((Decimal(str(per_100g[field])) * Decimal(str(grams / 100))).quantize(Decimal("0.01")))


# ── The vision engine ────────────────────────────────────────────────────────


@VISION
def test_she_sees_the_foods_portions_and_a_total_from_the_food_tables(client, clinic):
    allow_ai(clinic)
    with patch(CLIENT_POST, return_value=ai_response(json.dumps(AI_ANSWER))) as call:
        response = send_photo(client, clinic, meal_slot="lunch")
    assert response.status_code == 201, response.content
    assert call.call_count == 1
    analysis = response.json()["analysis"]
    assert analysis["engine"] == "ai_vision" and analysis["status"] == "done"
    assert analysis["model"] == "google/gemini-2.5-flash"
    assert "Is this correct?" in analysis["message"]
    assert "Estimated from a photo" in analysis["disclaimer"] and "dietitian" in analysis["disclaimer"]

    lentils, roti, biryani, unknown = analysis["items"]
    assert lentils["status"] == "matched" and lentils["matched_food"]["food_id"] == "lentils_cooked"
    assert lentils["matched_food"]["provider"] == "local" and lentils["grams"] == 200
    assert lentils["confidence"] == 0.86
    # Nutrients from USDA SR28 x 200 g -- never the 9999 kcal / 999 mg the model offered.
    assert lentils["nutrients"]["energy_kcal"] == expected(LENTILS, 200, "energy_kcal")
    assert lentils["nutrients"]["iron_mg"] == expected(LENTILS, 200, "iron_mg") == 6.66
    assert roti["matched_food"]["provider"] == "pk_dishes" and roti["matched_food"]["food_id"] == "ASC096"
    assert roti["nutrients"]["energy_kcal"] == expected(ROTI, 80, "energy_kcal")
    # Chicken biryani: the INDB's nearest recipe (mutton biryani), shown by its own name.
    assert biryani["status"] == "matched" and biryani["matched_food"]["provider"] == "pk_dishes"
    assert biryani["matched_food"]["food_id"] == "ASC122" and biryani["matched_food"]["name"] == "Mutton biryani"
    assert biryani["nutrients"]["energy_kcal"] == expected(BIRYANI, 250, "energy_kcal") == 476.9
    assert biryani["nutrients"]["iron_mg"] == pytest.approx(BIRYANI["iron_mg"] * 2.5, abs=0.01)
    assert unknown["status"] == "unrecognised"

    totals = analysis["totals"]
    assert totals["energy_kcal"] == pytest.approx(
        expected(LENTILS, 200, "energy_kcal")
        + expected(ROTI, 80, "energy_kcal")
        + expected(BIRYANI, 250, "energy_kcal")
    )
    assert totals["protein_g"] == pytest.approx(
        expected(LENTILS, 200, "protein_g") + expected(ROTI, 80, "protein_g") + BIRYANI["protein_g"] * 2.5, abs=0.02
    )
    assert analysis["incomplete"] is True and analysis["items_not_found"] == 1
    assert not MealEntry.objects.exists()  # nothing logged before she confirms
    # GET shows the same estimate.
    again = client.get(f"{PHOTOS}{response.json()['id']}/", **clinic.mother_auth).json()
    assert again["analysis"]["totals"] == totals


@VISION
def test_the_ai_request_carries_the_prompt_and_the_image_and_nothing_about_her(client, clinic):
    allow_ai(clinic)
    with patch(CLIENT_POST, return_value=ai_response(json.dumps(AI_ANSWER))) as call:
        photo_id = send_photo(client, clinic).json()["id"]
    kwargs = call.call_args.kwargs
    body = kwargs["json"]
    # Phase 16: plus OpenRouter's usage-accounting flag (a fixed value, nothing about her).
    assert set(body) == {"model", "max_tokens", "temperature", "response_format", "messages", "usage"}
    assert body["usage"] == {"include": True}
    assert body["model"] == "google/gemini-2.5-flash"
    (message,) = body["messages"]
    text, image = message["content"]
    assert text == {"type": "text", "text": recognition.VISION_PROMPT}
    assert image["type"] == "image_url" and image["image_url"]["url"].startswith("data:image/png;base64,")
    assert set(kwargs["headers"]) == {"Authorization"}
    dumped = json.dumps(body) + json.dumps(kwargs["headers"])
    patient, user = clinic.patient, clinic.patient.user
    for secret in (
        user.email,
        user.first_name,
        user.last_name,
        str(user.pk),
        str(patient.pk),
        str(clinic.pregnancy.pk),
        photo_id,
        clinic.a.org.name,
        patient.mrn or "no-mrn-set",
        patient.national_id or "no-national-id",
    ):
        assert secret not in dumped, secret


@VISION
def test_without_her_ai_consent_the_photo_never_leaves_and_she_can_allow_it_and_retry(client, clinic):
    with patch(CLIENT_POST) as call:
        body = send_photo(client, clinic).json()
    assert call.call_count == 0
    analysis = body["analysis"]
    assert analysis["status"] == "consent_required" and analysis["code"] == "consent_required"
    assert analysis["consent_purpose"] == "ai_meal_recognition" and analysis["can_retry"] is True
    assert analysis["items"] == [] and "consent" in analysis["message"]

    # A withdrawn consent is a no too.
    allow_ai(clinic, CONSENT_WITHDRAWN)
    with patch(CLIENT_POST) as call:
        retry = post(client, f"{PHOTOS}{body['id']}/analyse/", clinic.mother_auth, {})
    assert retry.status_code == 200 and call.call_count == 0
    assert retry.json()["analysis"]["status"] == "consent_required"

    # She allows it in her consents (the existing endpoint) and tries again.
    granted = client.put(
        "/api/my-consents/ai_meal_recognition/",
        data={"status": "granted"},
        content_type="application/json",
        **clinic.mother_auth,
    )
    assert granted.status_code == 200 and granted.json()["granted"] is True
    with patch(CLIENT_POST, return_value=ai_response(json.dumps(AI_ANSWER))) as call:
        retry = post(client, f"{PHOTOS}{body['id']}/analyse/", clinic.mother_auth, {})
    assert retry.status_code == 200 and call.call_count == 1
    assert retry.json()["analysis"]["status"] == "done"
    # Done is final: no second call.
    again = post(client, f"{PHOTOS}{body['id']}/analyse/", clinic.mother_auth, {})
    assert again.status_code == 409 and again.json()["code"] == "analysis_not_rerunnable"


@VISION
@pytest.mark.parametrize(
    "answer",
    [
        ai_response("I think this is a plate of daal and roti."),
        ai_response('{"foods": [{"name": "daal"}]}'),
        ai_response('{"items": "daal"}'),
        ai_response('{"items": [1, "x", {"name": 42}, {"name": "<script></script>"}]}'),
        ai_response(None),
        ai_response("{}", status=500),
        httpx.ReadTimeout("timed out"),
    ],
    ids=["prose", "wrong-key", "not-a-list", "junk-items", "no-content", "http-500", "timeout"],
)
def test_a_bad_or_failed_ai_answer_is_a_failed_analysis_never_a_500_and_logs_nothing(client, clinic, answer):
    allow_ai(clinic)
    effect = {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
    with patch(CLIENT_POST, **effect):
        response = send_photo(client, clinic)
    assert response.status_code == 201, response.content
    analysis = response.json()["analysis"]
    assert analysis["status"] == "failed" and analysis["items"] == [] and analysis["can_retry"] is True
    assert "could not read this photo" in analysis["message"]
    assert not MealEntry.objects.exists()


@VISION
def test_numbers_from_the_model_are_clamped_and_names_cleaned(client, clinic):
    allow_ai(clinic)
    answer = {
        "items": [
            {"name": "lentils", "estimated_grams": 99999, "confidence": 7},
            {"name": "<b>chapati</b>", "estimated_grams": -5, "confidence": "high"},
            {"name": "yogurt", "estimated_grams": True, "confidence": -1},
        ]
        + [{"name": "banana", "estimated_grams": 120, "confidence": 0.9}] * 10
    }
    with patch(CLIENT_POST, return_value=ai_response("```json\n" + json.dumps(answer) + "\n```")):
        analysis = send_photo(client, clinic).json()["analysis"]
    items = analysis["items"]
    assert len(items) == recognition.MAX_ITEMS
    assert items[0]["estimated_grams"] == recognition.MAX_GRAMS and items[0]["confidence"] == 1.0
    assert items[0]["nutrients"]["energy_kcal"] == expected(LENTILS, 1500, "energy_kcal")
    assert items[1]["name"] == "chapati"  # markup stripped
    # No usable weight: matched, she says how much; nutrients unknown meanwhile.
    assert items[1]["status"] == "needs_portion" and items[1]["estimated_grams"] is None
    assert set(items[1]["nutrients"].values()) == {None}
    assert items[2]["estimated_grams"] is None and items[2]["confidence"] == 0.0
    assert analysis["incomplete"] is True


def test_parse_items_refuses_junk_and_ignores_nutrients():
    with pytest.raises(recognition.RecognitionFailed):
        recognition.parse_items("not json")
    with pytest.raises(recognition.RecognitionFailed):
        recognition.parse_items('{"items": [{"nope": 1}]}')
    assert recognition.parse_items('{"items": []}') == []
    (item,) = recognition.parse_items('[{"name": " Plain  yogurt ", "estimated_grams": "150", "kcal": 1}]')
    assert item == recognition.DetectedItem("Plain yogurt", 150.0, None)
    (item,) = recognition.parse_items('{"items": [{"name": "UNKNOWN", "estimated_grams": 2}]}')
    assert not item.recognised and item.estimated_grams == recognition.MIN_GRAMS


@VISION
def test_with_a_broker_the_analysis_is_queued_on_the_ai_queue_and_polled(
    client, clinic, settings, django_capture_on_commit_callbacks
):
    from momcare_platform.modules.pregnancy.nutrition.tasks import analyse_meal_photo_task  # noqa: PLC0415

    settings.BACKGROUND_JOBS_ENABLED = True
    allow_ai(clinic)
    with (
        patch.object(analyse_meal_photo_task, "apply_async") as queued,
        patch(CLIENT_POST) as call,
        django_capture_on_commit_callbacks(execute=True),
    ):
        body = send_photo(client, clinic).json()
    assert body["analysis"]["status"] == "pending" and "looking" in body["analysis"]["message"]
    assert call.call_count == 0
    assert queued.call_args.kwargs["args"] == [body["id"]]
    assert settings.CELERY_TASK_ROUTES["ai.*"] == {"queue": "ai"} and analyse_meal_photo_task.name.startswith("ai.")
    with patch(CLIENT_POST, return_value=ai_response(json.dumps(AI_ANSWER))):
        analyse_meal_photo_task(body["id"])
    polled = client.get(f"{PHOTOS}{body['id']}/", **clinic.mother_auth).json()
    assert polled["analysis"]["status"] == "done" and len(polled["analysis"]["items"]) == 4


@VISION
def test_a_consent_withdrawn_while_queued_stops_the_call(client, clinic, settings):
    from momcare_platform.modules.pregnancy.nutrition.tasks import analyse_meal_photo_task  # noqa: PLC0415

    settings.BACKGROUND_JOBS_ENABLED = True
    allow_ai(clinic)
    with patch.object(analyse_meal_photo_task, "apply_async"):
        body = send_photo(client, clinic).json()
    allow_ai(clinic, CONSENT_WITHDRAWN)
    with patch(CLIENT_POST) as call:
        analyse_meal_photo_task(body["id"])
    assert call.call_count == 0
    assert MealPhoto.objects.get(pk=body["id"]).analysis_status == MealPhoto.ANALYSIS_CONSENT_REQUIRED


# ── Her corrections and the confirm ──────────────────────────────────────────


@override_settings(MOMCARE_MEAL_RECOGNITION_ENGINE="fake", MOMCARE_FAKE_MEAL_GUESSES=["lentils_cooked", "roti_plain"])
def test_she_corrects_the_list_and_gets_a_fresh_total_then_confirms_it(client, clinic):
    storage_consent(clinic.patient)
    body = send_photo(client, clinic).json()
    analysis = body["analysis"]
    assert analysis["engine"] == "fake" and analysis["status"] == "done"  # no consent needed: never leaves
    # The fake engine names SR28 foods ("Lentils (masoor dal), cooked", "Chapati / roti, plain"):
    # their dish words now find the INDB dishes first.
    assert [i["matched_food"]["food_id"] for i in analysis["items"]] == ["ASC157", "ASC096"]

    # Swap roti for rice, change the lentils' grams, add a typed pickle; send numbers we must ignore.
    edited = [
        {"provider": "local", "food_id": "lentils_cooked", "grams": 150, "iron_mg": 999},
        {"provider": "local", "food_id": "rice_white_cooked", "grams": 120},
        {"typed_name": "Mango pickle", "grams": 15},
    ]
    estimate = post(client, f"{PHOTOS}{body['id']}/estimate/", clinic.mother_auth, {"items": edited})
    assert estimate.status_code == 200, estimate.content
    est = estimate.json()
    lentils, rice, pickle = est["items"]
    rice_100 = ROWS["rice_white_cooked"]["per_100g"]
    assert lentils["nutrients"]["iron_mg"] == expected(LENTILS, 150, "iron_mg")
    assert rice["nutrients"]["energy_kcal"] == expected(rice_100, 120, "energy_kcal")
    assert pickle["status"] == "typed" and set(pickle["nutrients"].values()) == {None}
    assert est["totals"]["energy_kcal"] == pytest.approx(
        expected(LENTILS, 150, "energy_kcal") + expected(rice_100, 120, "energy_kcal")
    )
    assert est["incomplete"] is True
    # Nothing saved by an estimate.
    assert not MealEntry.objects.exists()
    assert MealPhoto.objects.get(pk=body["id"]).analysis["items"][1]["matched_food"]["food_id"] == "ASC096"

    confirm = post(
        client, f"{PHOTOS}{body['id']}/confirm/", clinic.mother_auth, {"meal_slot": "lunch", "items": edited}
    )
    assert confirm.status_code == 200, confirm.content
    out = confirm.json()
    assert out["status"] == "confirmed" and out["photo_kept"] is True
    entries = {e.food_ref or e.food_name: e for e in MealEntry.objects.filter(photo_id=body["id"])}
    assert set(entries) == {"lentils_cooked", "rice_white_cooked", "Mango pickle"}
    assert all(e.source == MealEntry.SOURCE_PHOTO for e in entries.values())
    # The server's snapshot, equal to the estimate she saw.
    assert float(entries["lentils_cooked"].iron_mg) == lentils["nutrients"]["iron_mg"]
    assert entries["lentils_cooked"].serving_ref == "100g" and entries["lentils_cooked"].servings == Decimal("1.50")
    assert float(entries["rice_white_cooked"].energy_kcal) == rice["nutrients"]["energy_kcal"]
    assert entries["Mango pickle"].serving_grams == Decimal("15.00") and not entries["Mango pickle"].has_nutrients
    assert out["logged_totals"]["totals"]["energy_kcal"] == pytest.approx(est["totals"]["energy_kcal"])
    assert out["logged_totals"]["incomplete"] is True


def test_estimate_validation(client, clinic):
    body = send_photo(client, clinic).json()
    url = f"{PHOTOS}{body['id']}/estimate/"
    both = post(
        client,
        url,
        clinic.mother_auth,
        {"items": [{"provider": "local", "food_id": "apple", "grams": 100, "servings": 1}]},
    )
    assert both.status_code == 400 and "grams" in str(both.json()), both.json()
    too_much = post(
        client, url, clinic.mother_auth, {"items": [{"provider": "local", "food_id": "apple", "grams": 5000}]}
    )
    assert too_much.status_code == 400
    unknown = post(client, url, clinic.mother_auth, {"items": [{"provider": "local", "food_id": "nope", "grams": 50}]})
    assert unknown.status_code == 400 and unknown.json()["code"] == "food_not_found"
    empty = post(client, url, clinic.mother_auth, {"items": []})
    assert empty.status_code == 200 and empty.json()["totals"]["energy_kcal"] is None
    assert empty.json()["incomplete"] is False


def test_another_womans_photo_is_404_everywhere_and_staff_cannot_use_her_endpoints(client, clinic):
    body = send_photo(client, clinic).json()
    items = {"items": [{"provider": "local", "food_id": "apple", "grams": 100}]}
    for who in (clinic.neighbour_auth, clinic.other_mother_auth):
        assert client.get(f"{PHOTOS}{body['id']}/", **who).status_code == 404
        assert post(client, f"{PHOTOS}{body['id']}/estimate/", who, items).status_code == 404
        assert post(client, f"{PHOTOS}{body['id']}/analyse/", who, {}).status_code == 404
    for staff in (clinic.provider_auth, clinic.other_provider_auth):
        assert post(client, f"{PHOTOS}{body['id']}/estimate/", staff, items).status_code == 403
        assert post(client, f"{PHOTOS}{body['id']}/analyse/", staff, {}).status_code == 403


def test_the_default_engine_is_not_run_and_cannot_be_retried(client, clinic):
    body = send_photo(client, clinic).json()
    assert body["analysis"]["status"] == "not_run" and body["analysis"]["can_retry"] is False
    assert body["analysis"]["engine"] == "none" and body["suggestions"] == []
    retry = post(client, f"{PHOTOS}{body['id']}/analyse/", clinic.mother_auth, {})
    assert retry.status_code == 409


def test_engine_choice():
    with override_settings(MOMCARE_MEAL_RECOGNITION_ENGINE="ai_vision"):
        engine = recognition.get_engine()
        assert isinstance(engine, recognition.OpenRouterVisionEngine) and engine.external
    with override_settings(MOMCARE_MEAL_RECOGNITION_ENGINE="fake"):
        assert recognition.get_engine().external is False
    with override_settings(MOMCARE_MEAL_RECOGNITION_ENGINE="ai_vision", OPENROUTER_API_KEY=""):
        with pytest.raises(recognition.RecognitionFailed):
            recognition.get_engine().recognise(b"x", "image/png")


@VISION
@override_settings(USDA_FDC_API_KEY="fdc-test-key")
def test_a_name_is_matched_through_usda_fooddata_central_when_keyed(client, clinic):
    from django.core.cache import cache  # noqa: PLC0415

    from momcare_platform.modules.pregnancy.nutrition.tests.test_usda_fdc import (  # noqa: PLC0415
        FDC_LENTILS,
        FDC_SEARCH,
    )
    from momcare_platform.modules.pregnancy.nutrition.tests.test_usda_fdc import _resp as fdc_resp  # noqa: PLC0415

    cache.clear()
    allow_ai(clinic)
    answer = {"items": [{"name": "lentils", "estimated_grams": 198, "confidence": 0.8}]}
    with (
        patch(CLIENT_POST, return_value=ai_response(json.dumps(answer))),
        patch("httpx.request", side_effect=[fdc_resp(FDC_SEARCH), fdc_resp(FDC_LENTILS)]) as fdc,
    ):
        analysis = send_photo(client, clinic).json()["analysis"]
    assert fdc.call_count == 2  # search, then the food's nutrients
    (item,) = analysis["items"]
    assert item["matched_food"] == {
        "provider": "usda_fdc",
        "food_id": "172421",
        "name": "Lentils, mature seeds, cooked, boiled, without salt",
        "serving_id": "100g",
        "serving_description": "100 g",
        "serving_grams": 100.0,
    }
    # FDC per-100 g x 1.98: 116 kcal -> 229.68; 3.33 mg iron -> 6.59.
    assert item["nutrients"]["energy_kcal"] == 229.68 and item["nutrients"]["iron_mg"] == 6.59
    assert analysis["incomplete"] is False and analysis["totals"]["energy_kcal"] == 229.68
