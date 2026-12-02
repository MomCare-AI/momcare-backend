"""Pakistani / South Asian dishes and Urdu food words in the food search.

API-level against real Postgres; only the external providers' HTTP is mocked.
The dish table is generated from the Indian Nutrient Databank (INDB 2024) by
``scripts/build_dish_table.py``; these tests read it back, they never restate
its numbers by hand."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from django.test import override_settings

from momcare_platform.modules.pregnancy.nutrition import dish_table, foods, photo_analysis
from momcare_platform.modules.pregnancy.nutrition.models import NUTRIENT_FIELDS, MealEntry
from momcare_platform.modules.pregnancy.nutrition.urdu_aliases import to_english

pytestmark = pytest.mark.django_db

SEARCH = "/api/my-nutrition/foods/"
ENTRIES = "/api/my-nutrition/entries/"
DISHES = {row["code"]: row for row in dish_table.DISHES}
BIRYANI = DISHES["ASC122"]


def search(client, clinic, q):
    response = client.get(SEARCH, {"q": q}, **clinic.mother_auth)
    assert response.status_code == 200, response.content
    return response.json()


def _resp(payload, status=200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload
    return response


# ── Urdu words ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("query", "english"),
    [
        ("daal chawal", "lentils rice"),
        ("Aloo ka paratha", "potato paratha"),
        ("murgh biryani", "chicken biryani"),
        ("anda", "egg"),
        ("doodh", "milk"),
        ("dahi", "yogurt"),
        ("palak", "spinach"),
        ("sabzi", "vegetables"),
        ("bakra gosht", "mutton"),
        ("gosht", "meat"),
        ("roti chapati", "chapati"),
        ("chai", "tea"),
        ("chicken soup", "chicken soup"),  # English passes through untouched
    ],
)
def test_urdu_words_become_english_for_the_external_providers(query, english):
    assert to_english(query) == english


def test_the_alias_map_holds_words_only():
    from momcare_platform.modules.pregnancy.nutrition import urdu_aliases  # noqa: PLC0415

    for table in (urdu_aliases.WORDS, urdu_aliases.PHRASES):
        for alias, term in table.items():
            assert alias == alias.lower().strip() and term and not any(ch.isdigit() for ch in alias + term)


# ── The dish table itself ────────────────────────────────────────────────────


def test_the_generated_dish_table_passes_its_own_unit_checks():
    """Guards a hand edit of the generated file: every row keeps the build checks."""
    assert len(dish_table.DISHES) >= 60
    assert len(DISHES) == len(dish_table.DISHES)  # codes unique
    for row in dish_table.DISHES:
        per = row["per_100g"]
        assert set(per) == set(NUTRIENT_FIELDS)
        p, c, f, fib = (per[k] or 0 for k in ("protein_g", "carbohydrate_g", "fat_g", "fibre_g"))
        assert abs(per["energy_kcal"] - (4 * p + 4 * c + 9 * f)) <= 0.12 * per["energy_kcal"], row["code"]
        assert p + c + f + fib <= 100 and f <= 35, row["code"]
        assert (per["sodium_mg"] or 0) <= 4000 and (per["iron_mg"] or 0) <= 40, row["code"]
        assert row["servings"][0] == {"serving_id": "100g", "description": "100 g", "grams": 100.0}
        assert all(0 < s["grams"] <= 500 for s in row["servings"])
        assert row["phrases"]


# ── Search ───────────────────────────────────────────────────────────────────


def test_a_dish_search_puts_the_indb_dishes_first_and_says_where_they_come_from(client, clinic):
    body = search(client, clinic, "biryani")
    # The rest of the chain is described exactly as before.
    assert body["provider"] == "local" and body["fallback_reason"] == "no_api_key"
    assert body["dish_source"] == dish_table.SOURCE and "Curr Dev Nutr 2024" in body["dish_source"]
    first = body["results"][0]
    assert first["provider"] == "pk_dishes" and first["food_id"] == "ASC122" and first["name"] == "Mutton biryani"
    assert {r["food_id"] for r in body["results"] if r["provider"] == "pk_dishes"} == {"ASC122", "ASC123"}
    plate = next(s for s in first["servings"] if s["serving_id"] == "s1")
    assert plate["description"] == "1 plate (208 g)" and plate["grams"] == 208.0
    hundred = next(s for s in first["servings"] if s["serving_id"] == "100g")
    assert hundred["nutrients"]["iron_mg"] == BIRYANI["per_100g"]["iron_mg"]


def test_a_dish_the_table_lacks_gets_its_nearest_recipe_and_says_so(client, clinic):
    body = search(client, clinic, "chicken biryani")
    first = body["results"][0]
    assert first["food_id"] == "ASC122" and first["name"] == "Mutton biryani"
    assert "closest recipe for 'chicken biryani'" in first["description"]
    assert search(client, clinic, "Murgh Biryani")["results"][0]["food_id"] == "ASC122"


@pytest.mark.parametrize(
    ("query", "code"),
    [
        ("aloo gobi", "ASC171"),
        ("aloo gob", "ASC171"),  # still typing
        ("daal", "ASC151"),
        ("saag", "ASC217"),
        ("chana masala", "BFP185"),
        ("kheer", "ASC282"),
        ("gajar ka halwa", "ASC295"),
        ("raita", "ASC273"),
        ("lassi", "ASC021"),
        ("paratha", "ASC097"),
        ("aloo paratha", "ASC098"),
        ("chicken karahi", "OSR066"),
    ],
)
def test_everyday_dish_names_find_their_dish(client, clinic, query, code):
    assert search(client, clinic, query)["results"][0]["food_id"] == code


@pytest.mark.parametrize(
    ("query", "plain"), [("egg", "egg_boiled"), ("milk", "milk_whole"), ("aloo", "potato_boiled")]
)
def test_a_bare_ingredient_still_finds_the_plain_food_not_a_dish(client, clinic, query, plain):
    body = search(client, clinic, query)
    assert body["dish_source"] is None
    assert all(r["provider"] == "local" for r in body["results"])
    assert plain in {r["food_id"] for r in body["results"]}


def test_dishes_lead_and_the_plain_foods_follow(client, clinic):
    body = search(client, clinic, "daal")
    providers = [r["provider"] for r in body["results"]]
    assert providers[0] == "pk_dishes" and "local" in providers
    assert providers.index("local") > max(i for i, p in enumerate(providers) if p == "pk_dishes")
    assert "lentils_cooked" in {r["food_id"] for r in body["results"]}
    assert len(body["results"]) <= foods.MAX_RESULTS


def test_dish_detail_and_unknown_dish(client, clinic):
    ok = client.get("/api/my-nutrition/foods/pk_dishes/ASC122/", **clinic.mother_auth)
    assert ok.status_code == 200
    assert ok.json()["provider"] == "pk_dishes" and [s["serving_id"] for s in ok.json()["servings"]] == ["100g", "s1"]
    assert client.get("/api/my-nutrition/foods/pk_dishes/ASC999/", **clinic.mother_auth).status_code == 404
    # An SR28 code is not a dish code.
    assert client.get("/api/my-nutrition/foods/pk_dishes/roti_plain/", **clinic.mother_auth).status_code == 404


@override_settings(USDA_FDC_API_KEY="fdc-key-x")
def test_the_external_provider_is_asked_in_english(client, clinic):
    with patch("httpx.request", return_value=_resp({"foods": []})) as request:
        body = search(client, clinic, "palak")
    assert request.call_args.kwargs["json"]["query"] == "spinach"
    assert body["translated_query"] == "spinach"
    # USDA had nothing: the local table answered, with her own word.
    assert body["provider"] == "local" and body["fallback_reason"] == "no_results"
    assert "spinach_cooked" in {r["food_id"] for r in body["results"]}


def test_provider_order():
    assert [p.name for p in foods.provider_chain()] == ["pk_dishes", "local"]
    with override_settings(FATSECRET_CLIENT_ID="a", FATSECRET_CLIENT_SECRET="b", USDA_FDC_API_KEY="c"):
        assert [p.name for p in foods.provider_chain()] == ["pk_dishes", "fatsecret", "usda_fdc", "local"]


# ── Logging and photos ───────────────────────────────────────────────────────


def test_logging_a_dish_snapshots_the_servers_values_never_the_apps(client, clinic):
    response = client.post(
        ENTRIES,
        data={
            "meal_slot": "dinner",
            "provider": "pk_dishes",
            "food_id": "ASC122",
            "serving_id": "s1",
            "servings": 1,
            "iron_mg": 999,
            "nutrients": {"energy_kcal": 5},
        },
        content_type="application/json",
        **clinic.mother_auth,
    )
    assert response.status_code == 201, response.content
    entry = response.json()
    assert entry["provider"] == "pk_dishes"
    expected_iron = round(BIRYANI["per_100g"]["iron_mg"] * 208 / 100, 2)
    assert entry["nutrients"]["iron_mg"] == expected_iron
    row = MealEntry.objects.get(pk=entry["id"])
    assert row.food_ref == "ASC122" and row.serving_ref == "s1" and row.serving_grams == Decimal("208.00")
    assert row.food_name == "Mutton biryani"
    assert float(row.energy_kcal) == round(BIRYANI["per_100g"]["energy_kcal"] * 208 / 100, 2)


@pytest.mark.parametrize("name", ["chicken biryani", "Chicken Biryani", "murgh biryani"])
def test_a_recognised_dish_name_matches_the_dish_table(name):
    food = photo_analysis.match_food(name)
    assert food is not None and food.provider == "pk_dishes" and food.food_id == "ASC122"
    serving = photo_analysis.gram_serving(food)
    assert serving is not None and serving.serving_id == "100g"


# ── A real match beats a closest-recipe stand-in (found live, 2 Dec 2026) ─────

_FDC_CHICKEN_BIRYANI = {
    "fdcId": 2709001,
    "description": "Biryani with chicken",
    "dataType": "Survey (FNDDS)",
    "foodNutrients": [
        {"type": "FoodNutrient", "nutrient": {"id": 1008, "number": "208", "unitName": "kcal"}, "amount": 104.0},
        {"type": "FoodNutrient", "nutrient": {"id": 1003, "number": "203", "unitName": "g"}, "amount": 7.15},
    ],
    "foodPortions": [],
}


def _fdc(method, url, **kwargs):
    if url.endswith("/foods/search"):
        return _resp({"foods": [_FDC_CHICKEN_BIRYANI]})
    return _resp(_FDC_CHICKEN_BIRYANI)


@override_settings(USDA_FDC_API_KEY="fdc-key-x")
def test_an_exact_name_from_another_table_outranks_the_closest_recipe(client, clinic):
    with patch("httpx.request", side_effect=_fdc):
        body = search(client, clinic, "chicken biryani")
    names = [r["name"] for r in body["results"]]
    # USDA's real chicken biryani first; the mutton stand-in still offered after it.
    assert names[0] == "Biryani with chicken"
    assert "Mutton biryani" in names


@override_settings(USDA_FDC_API_KEY="fdc-key-x")
def test_a_photo_of_chicken_biryani_matches_the_real_food_not_the_stand_in():
    with patch("httpx.request", side_effect=_fdc):
        food = photo_analysis.match_food("chicken biryani")
    assert food is not None and food.provider == "usda_fdc" and food.name == "Biryani with chicken"


@override_settings(USDA_FDC_API_KEY="fdc-key-x")
def test_a_dish_the_table_really_has_still_leads(client, clinic):
    with patch("httpx.request", side_effect=_fdc):
        body = search(client, clinic, "biryani")
    # "biryani" names the table's own dishes exactly: they keep the lead.
    assert body["results"][0]["provider"] == "pk_dishes"
