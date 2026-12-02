"""The Nutrition Score's arithmetic and the requirements table, as pure functions."""

from __future__ import annotations

from momcare_platform.modules.pregnancy.nutrition import requirements as rq
from momcare_platform.modules.pregnancy.nutrition.scoring import score_day


def entry(**nutrients):
    base = dict.fromkeys(
        ("energy_kcal", "protein_g", "carbohydrate_g", "fat_g", "fibre_g", "calcium_mg", "iron_mg", "sodium_mg")
    )
    return {"meal_slot": "lunch", **base, **nutrients}


FULL = entry(
    energy_kcal=2000,
    protein_g=80,
    carbohydrate_g=200,
    fat_g=60,
    fibre_g=30,
    calcium_mg=1100,
    iron_mg=27,
    sodium_mg=900,
)


def component(result, nutrient):
    return next(c for c in result["components"] if c["nutrient"] == nutrient)


def test_nothing_logged_is_no_score_not_zero_and_not_full():
    result = score_day([], rq.requirements_for(age=28, conditions=()))
    assert result["status"] == "not_logged" and result["score"] is None


def test_a_day_that_meets_every_target_scores_100():
    assert score_day([FULL], rq.requirements_for(age=28, conditions=()))["score"] == 100


def test_reach_points_are_counted_over_target_capped_at_one():
    half = entry(protein_g=35.5, iron_mg=13.5, calcium_mg=500, fibre_g=14, carbohydrate_g=87.5, energy_kcal=900)
    result = score_day([half], rq.requirements_for(age=28, conditions=()))
    assert result["score"] == 50
    assert component(result, "protein_g")["status"] == "below"


def test_a_typed_food_with_no_data_never_raises_the_score():
    reqs = rq.requirements_for(age=28, conditions=())
    alone = score_day([entry(protein_g=35.5)], reqs)
    with_unknown = score_day([entry(protein_g=35.5), entry()], reqs)
    assert with_unknown["score"] == alone["score"]
    assert with_unknown["complete"] is False and with_unknown["entries_without_nutrients"] == 1
    assert component(with_unknown, "protein_g")["lower_bound"] is True


def test_sodium_limit_is_scored_only_when_proven_exceeded():
    reqs = rq.requirements_for(age=28, conditions=(rq.HYPERTENSION,))
    under = score_day([FULL], reqs, conditions=(rq.HYPERTENSION,))
    sodium = component(under, "sodium_mg")
    assert sodium["status"] == "not_measurable" and not sodium["in_score"]
    assert under["score"] == 100  # left out, not counted as full points of its own

    salty = {**FULL, "sodium_mg": 3450}  # 1150 over a 2300 limit: half the points
    over = score_day([salty], reqs, conditions=(rq.HYPERTENSION,))
    assert component(over, "sodium_mg")["status"] == "over"
    assert component(over, "sodium_mg")["points"] == 0.5
    # 5 reach nutrients at weight 1 (all met) + sodium at weight 2 with 0.5.
    assert over["score"] == round(100 * (5 + 2 * 0.5) / 7)


def test_diabetes_doubles_carbohydrate_and_refuses_points_above_the_amdr():
    reqs = rq.requirements_for(age=28, conditions=(rq.DIABETES,))
    assert component({"components": [r.as_dict() for r in reqs]}, "carbohydrate_g")["weight"] == 2
    ok = score_day([FULL], reqs, conditions=(rq.DIABETES,))  # 200 g * 4 / 2000 kcal = 40%
    assert ok["score"] == 100 and ok["carbohydrate_share_of_energy"] == 40.0
    sugary = {**FULL, "carbohydrate_g": 400, "energy_kcal": 2000}  # 80% of energy
    high = score_day([sugary], reqs, conditions=(rq.DIABETES,))
    assert component(high, "carbohydrate_g")["status"] == "above_range"
    assert high["score"] == round(100 * 4 / 6)


def test_anaemia_doubles_iron():
    reqs = {r.nutrient: r for r in rq.requirements_for(age=28, conditions=(rq.ANAEMIA,))}
    assert reqs["iron_mg"].weight == 2 and reqs["iron_mg"].target == 27.0


def test_an_adolescent_needs_more_calcium_and_an_unknown_age_is_not_guessed_young():
    by_age = {
        age: next(r for r in rq.requirements_for(age=age, conditions=()) if r.nutrient == "calcium_mg").target
        for age in (17, 18, 19, None)
    }
    assert by_age == {17: 1300.0, 18: 1300.0, 19: 1000.0, None: 1000.0}


def test_every_requirement_names_a_source_that_exists():
    for conditions in ((), (rq.ANAEMIA, rq.HYPERTENSION, rq.DIABETES)):
        for req in rq.requirements_for(age=30, conditions=conditions):
            assert req.sources and all(key in rq.SOURCES for key in req.sources)
