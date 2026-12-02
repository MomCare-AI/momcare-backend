"""USDA FoodData Central as a food-search provider.

API-level against real Postgres; only FDC's HTTP (``httpx.request``) is mocked.
The payloads follow the FDC API v1 shapes: search results carry flat
``nutrientId``/``unitName``/``value`` rows, ``/food/{fdcId}?format=full``
nested ``nutrient`` objects with ``amount`` and gram-weighed ``foodPortions``.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from unittest.mock import MagicMock, patch

import httpx
import pytest
from django.test import override_settings

from momcare_platform.modules.pregnancy.nutrition import foods
from momcare_platform.modules.pregnancy.nutrition.models import MealEntry

pytestmark = pytest.mark.django_db

KEY = "fdc-key-must-never-leak"
keyed = override_settings(USDA_FDC_API_KEY=KEY)
SEARCH = "/api/my-nutrition/foods/"
ENTRIES = "/api/my-nutrition/entries/"


def _resp(payload, status=200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload
    return response


FDC_SEARCH = {
    "totalHits": 3,
    "foods": [
        {
            "fdcId": 172421,
            "description": "Lentils, mature seeds, cooked, boiled, without salt",
            "dataType": "SR Legacy",
            "foodNutrients": [{"nutrientId": 1089, "nutrientNumber": "303", "unitName": "MG", "value": 3.33}],
        },
        {"fdcId": 2003, "description": "Dal, lentil curry", "dataType": "Survey (FNDDS)", "foodNutrients": []},
        # Our own filter too: a branded label never reaches her, whatever FDC sends.
        {"fdcId": 999, "description": "BRAND X DAL MIX", "dataType": "Branded", "foodNutrients": []},
    ],
}


def _nutrient(nid, number, unit, amount):
    return {"type": "FoodNutrient", "nutrient": {"id": nid, "number": number, "unitName": unit}, "amount": amount}


# SR Legacy #16070 (FDC 172421), per 100 g -- the same food the local table carries.
FDC_LENTILS = {
    "fdcId": 172421,
    "description": "Lentils, mature seeds, cooked, boiled, without salt",
    "dataType": "SR Legacy",
    "foodNutrients": [
        _nutrient(1008, "208", "kcal", 116.0),
        _nutrient(1062, "268", "kJ", 485.0),  # energy in kJ: ignored, kcal is the unit we store
        _nutrient(1003, "203", "g", 9.02),
        _nutrient(1005, "205", "g", 20.13),
        _nutrient(1004, "204", "g", 0.38),
        _nutrient(1079, "291", "g", 7.9),
        _nutrient(1087, "301", "mg", 19.0),
        _nutrient(1089, "303", "mg", 3.33),
        _nutrient(1093, "307", "mg", 2.0),
    ],
    "foodPortions": [
        {"id": 85678, "amount": 1.0, "gramWeight": 198.0, "modifier": "cup", "measureUnit": {"name": "undetermined"}},
        {"id": 1, "amount": 1.0, "gramWeight": 0, "modifier": "pinch"},  # no weight: not a serving
    ],
}


def _calls(mock, method):
    return [c for c in mock.call_args_list if c.args[0] == method]


# ── Search ────────────────────────────────────────────────────────────────────


@keyed
def test_search_asks_fdc_for_generic_foods_only_and_never_returns_the_key(client, clinic):
    with patch("httpx.request", return_value=_resp(FDC_SEARCH)) as request:
        first = client.get(f"{SEARCH}?q=lentils", **clinic.mother_auth)
        again = client.get(f"{SEARCH}?q=Lentils ", **clinic.mother_auth)
    assert first.status_code == 200, first.content
    body = first.json()
    assert body["provider"] == "usda_fdc" and body["fallback_reason"] is None
    assert "FoodData Central" in body["source"]
    assert [r["food_id"] for r in body["results"]] == ["172421", "2003"]
    assert body["results"][0]["servings"] is None  # portions come from Get Food
    assert body["results"][0]["description"] == "USDA FoodData Central #172421 (SR Legacy)"
    # One HTTP call: the second (same words) search came from the cache.
    assert request.call_count == 1 and again.json() == body
    call = request.call_args
    assert call.args == ("POST", foods.FDC_SEARCH_URL)
    assert call.kwargs["json"]["dataType"] == ["Foundation", "SR Legacy", "Survey (FNDDS)"]
    # The key travels in a header, never in the URL or the body.
    assert call.kwargs["headers"]["X-Api-Key"] == KEY
    assert KEY not in call.args[1] and KEY not in str(call.kwargs["json"])
    assert KEY not in first.content.decode()


@keyed
def test_an_empty_fdc_answer_falls_back_to_the_local_table(client, clinic):
    # FDC has no "palak"; the local table knows the everyday word.
    with patch("httpx.request", return_value=_resp({"foods": []})):
        body = client.get(f"{SEARCH}?q=palak", **clinic.mother_auth).json()
    assert body["provider"] == "local" and body["fallback_reason"] == "no_results"
    assert any(r["food_id"] == "spinach_cooked" for r in body["results"])


@keyed
@pytest.mark.parametrize(
    "failure",
    [
        {"side_effect": httpx.ConnectTimeout("down")},
        {"return_value": _resp({"error": "boom"}, status=500)},
        {"return_value": _resp({"error": {"code": "API_KEY_INVALID"}}, status=403)},
        {"return_value": MagicMock(status_code=200, json=MagicMock(side_effect=ValueError("html")))},
    ],
    ids=["timeout", "http-500", "bad-key", "not-json"],
)
def test_a_failing_fdc_falls_back_to_the_local_table_and_never_logs_the_key(client, clinic, failure):
    # A handler on the module's own logger: other tests' logging config may
    # stop propagation to the root logger that caplog listens on...
    records: list[logging.LogRecord] = []
    handler = logging.Handler(logging.DEBUG)
    handler.emit = records.append  # type: ignore[method-assign,assignment]
    # ...and may have disabled existing loggers (dictConfig's default).
    was_disabled, old_level = foods.logger.disabled, foods.logger.level
    foods.logger.disabled = False
    foods.logger.setLevel(logging.DEBUG)
    foods.logger.addHandler(handler)
    try:
        with patch("httpx.request", **failure):
            response = client.get(f"{SEARCH}?q=palak", **clinic.mother_auth)
    finally:
        foods.logger.removeHandler(handler)
        foods.logger.disabled, foods.logger.level = was_disabled, old_level
    logged = "\n".join(r.getMessage() for r in records)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["provider"] == "local" and body["fallback_reason"] == "provider_unavailable"
    assert any(r["food_id"] == "spinach_cooked" for r in body["results"])
    assert "usda_fdc unavailable" in logged
    assert KEY not in logged and KEY not in response.content.decode()


@keyed
def test_a_rate_limit_pauses_fdc_for_a_while(client, clinic):
    with patch("httpx.request", return_value=_resp({}, status=429)) as request:
        limited = client.get(f"{SEARCH}?q=rice", **clinic.mother_auth).json()
        paused = client.get(f"{SEARCH}?q=milk", **clinic.mother_auth).json()
    assert limited["provider"] == paused["provider"] == "local"
    assert limited["fallback_reason"] == paused["fallback_reason"] == "provider_unavailable"
    assert request.call_count == 1  # the second search did not spend another refused call


@override_settings(
    USDA_FDC_API_KEY=KEY, FATSECRET_CLIENT_ID="client-id-x", FATSECRET_CLIENT_SECRET="super-secret-value"
)
def test_order_is_fatsecret_then_fdc_then_local(client, clinic):
    with (
        patch("httpx.post", side_effect=httpx.ConnectTimeout("fatsecret down")),
        patch("httpx.request", return_value=_resp(FDC_SEARCH)),
    ):
        body = client.get(f"{SEARCH}?q=lentils", **clinic.mother_auth).json()
    assert body["provider"] == "usda_fdc" and body["fallback_reason"] == "provider_unavailable"


def test_without_a_key_fdc_is_never_asked(client, clinic):
    with patch("httpx.request") as request:
        body = client.get(f"{SEARCH}?q=dal", **clinic.mother_auth).json()
        detail = client.get("/api/my-nutrition/foods/usda_fdc/172421/", **clinic.mother_auth)
    assert body["provider"] == "local" and body["fallback_reason"] == "no_api_key"
    assert detail.status_code == 404
    request.assert_not_called()


# ── Detail and logging ───────────────────────────────────────────────────────


@keyed
def test_get_food_maps_nutrients_by_id_and_portions_by_gram_weight(client, clinic):
    with patch("httpx.request", return_value=_resp(FDC_LENTILS)) as request:
        response = client.get("/api/my-nutrition/foods/usda_fdc/172421/", **clinic.mother_auth)
        client.get("/api/my-nutrition/foods/usda_fdc/172421/", **clinic.mother_auth)
    assert response.status_code == 200, response.content
    food = response.json()
    assert food["provider"] == "usda_fdc" and food["food_id"] == "172421"
    assert [s["serving_id"] for s in food["servings"]] == ["100g", "p85678"]
    hundred, cup = food["servings"]
    assert hundred["nutrients"] == {
        "energy_kcal": 116.0,
        "protein_g": 9.02,
        "carbohydrate_g": 20.13,
        "fat_g": 0.38,
        "fibre_g": 7.9,
        "calcium_mg": 19.0,
        "iron_mg": 3.33,
        "sodium_mg": 2.0,
    }
    assert cup["description"] == "1 cup" and cup["grams"] == 198.0
    assert cup["nutrients"]["iron_mg"] == round(3.33 * 1.98, 2)
    assert request.call_count == 1  # cached
    assert request.call_args.args == ("GET", foods.FDC_FOOD_URL.format(fdc_id="172421"))
    assert KEY not in response.content.decode()


def test_foundation_energy_and_the_abridged_shape():
    # Foundation foods often report energy only as Atwater factors (2047/2048);
    # the abridged format names nutrients by their legacy number.
    full = foods._fdc_per_100g([_nutrient(2048, "958", "kcal", 120.0), _nutrient(2047, "957", "kcal", 118.0)])
    assert full["energy_kcal"] == 118.0  # general factors preferred over specific
    abridged = foods._fdc_per_100g(
        [{"number": "303", "amount": 2.5, "unitName": "mg"}, {"number": "301", "amount": 40, "unitName": "µg"}]
    )
    assert abridged["iron_mg"] == 2.5
    assert abridged["calcium_mg"] is None  # wrong unit: unknown, never a wrong number
    assert abridged["protein_g"] is None  # missing: unknown, never 0


@keyed
def test_get_food_refuses_branded_unknown_and_odd_ids(client, clinic):
    branded = {**FDC_LENTILS, "dataType": "Branded"}
    with patch("httpx.request", side_effect=[_resp(branded), _resp({}, status=404)]) as request:
        assert client.get("/api/my-nutrition/foods/usda_fdc/1/", **clinic.mother_auth).status_code == 404
        assert client.get("/api/my-nutrition/foods/usda_fdc/2/", **clinic.mother_auth).status_code == 404
        assert client.get("/api/my-nutrition/foods/usda_fdc/abc/", **clinic.mother_auth).status_code == 404
    assert request.call_count == 2  # "abc" never left the server


@keyed
def test_get_food_while_fdc_is_down_is_a_503_not_a_500(client, clinic):
    with patch("httpx.request", side_effect=httpx.ReadTimeout("slow")):
        response = client.get("/api/my-nutrition/foods/usda_fdc/172421/", **clinic.mother_auth)
    assert response.status_code == 503 and response.json()["code"] == "food_provider_unavailable"


@keyed
def test_logging_an_fdc_food_snapshots_the_servers_nutrients(client, clinic):
    with patch("httpx.request", return_value=_resp(FDC_LENTILS)):
        created = client.post(
            ENTRIES,
            data={
                "meal_slot": "lunch",
                "provider": "usda_fdc",
                "food_id": "172421",
                "serving_id": "p85678",
                "servings": 2,
                "nutrients": {"iron_mg": 999},
            },
            content_type="application/json",
            **clinic.mother_auth,
        )
    assert created.status_code == 201, created.content
    entry = created.json()
    assert entry["provider"] == "usda_fdc"
    assert entry["nutrients"]["iron_mg"] == round(round(3.33 * 1.98, 2) * 2, 2)  # never the 999 the app sent
    row = MealEntry.objects.get(pk=entry["id"])
    assert row.provider == MealEntry.PROVIDER_USDA_FDC and row.food_ref == "172421" and row.serving_ref == "p85678"
    assert row.serving_grams == Decimal("198.00") and row.food_name.startswith("Lentils")
    assert KEY not in created.content.decode()
