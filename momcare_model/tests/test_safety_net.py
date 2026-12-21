"""Table-driven tests for the guideline safety net: every band edge, both sides.

Pure-function tests like ``momcare_model``'s others -- no database.
"""

from __future__ import annotations

import pytest

from momcare_model import safety_net as net
from momcare_model.safety_net import HIGH, LOW, MEDIUM

# (input field, value, extra values, expected metric, expected level, expected band)
EDGES = [
    # Systolic: High <90 | Medium 90-99 | Normal 100-139 | Medium 140-159 | High >=160
    ("systolic_bp", 89, {}, "systolic_bp", HIGH, "severe_low"),
    ("systolic_bp", 89.99, {}, "systolic_bp", HIGH, "severe_low"),
    ("systolic_bp", 90, {}, "systolic_bp", MEDIUM, "below_normal"),
    ("systolic_bp", 99, {}, "systolic_bp", MEDIUM, "below_normal"),
    ("systolic_bp", 100, {}, "systolic_bp", LOW, "normal"),
    ("systolic_bp", 139, {}, "systolic_bp", LOW, "normal"),
    ("systolic_bp", 140, {}, "systolic_bp", MEDIUM, "above_normal"),
    ("systolic_bp", 159, {}, "systolic_bp", MEDIUM, "above_normal"),
    ("systolic_bp", 159.99, {}, "systolic_bp", MEDIUM, "above_normal"),
    ("systolic_bp", 160, {}, "systolic_bp", HIGH, "severe_high"),
    # Diastolic: Medium <=56 (national MEWS 2024 red line, used as Medium) | Normal 57-89 | Medium 90-109 | High >=110
    ("diastolic_bp", 20, {}, "diastolic_bp", MEDIUM, "below_normal"),
    ("diastolic_bp", 56, {}, "diastolic_bp", MEDIUM, "below_normal"),
    ("diastolic_bp", 56.9, {}, "diastolic_bp", MEDIUM, "below_normal"),
    ("diastolic_bp", 57, {}, "diastolic_bp", LOW, "normal"),
    ("diastolic_bp", 89, {}, "diastolic_bp", LOW, "normal"),
    ("diastolic_bp", 90, {}, "diastolic_bp", MEDIUM, "above_normal"),
    ("diastolic_bp", 109, {}, "diastolic_bp", MEDIUM, "above_normal"),
    ("diastolic_bp", 110, {}, "diastolic_bp", HIGH, "severe_high"),
    # Heart rate: High <40 | Medium 40-49 | Normal 50-100 | Medium 101-120 | High >120
    ("heart_rate", 39, {}, "heart_rate", HIGH, "severe_low"),
    ("heart_rate", 40, {}, "heart_rate", MEDIUM, "below_normal"),
    ("heart_rate", 49, {}, "heart_rate", MEDIUM, "below_normal"),
    ("heart_rate", 50, {}, "heart_rate", LOW, "normal"),
    ("heart_rate", 100, {}, "heart_rate", LOW, "normal"),
    ("heart_rate", 101, {}, "heart_rate", MEDIUM, "above_normal"),
    ("heart_rate", 120, {}, "heart_rate", MEDIUM, "above_normal"),
    ("heart_rate", 121, {}, "heart_rate", HIGH, "severe_high"),
    # Respiratory rate: High <10 | (no Medium low) | Normal 10-20 | Medium 21-30 | High >30
    ("respiratory_rate", 9, {}, "respiratory_rate", HIGH, "severe_low"),
    ("respiratory_rate", 10, {}, "respiratory_rate", LOW, "normal"),
    ("respiratory_rate", 20, {}, "respiratory_rate", LOW, "normal"),
    ("respiratory_rate", 21, {}, "respiratory_rate", MEDIUM, "above_normal"),
    ("respiratory_rate", 30, {}, "respiratory_rate", MEDIUM, "above_normal"),
    ("respiratory_rate", 31, {}, "respiratory_rate", HIGH, "severe_high"),
    # Temperature (°F in, °C bands): High <35 | Medium 35-35.9 | Normal 36-37.9 | High >=38 (100.4 °F)
    ("body_temp_f", 94.9, {}, "body_temp_c", HIGH, "severe_low"),  # 34.94 °C
    ("body_temp_f", 95.0, {}, "body_temp_c", MEDIUM, "below_normal"),  # 35.0
    ("body_temp_f", 96.7, {}, "body_temp_c", MEDIUM, "below_normal"),  # 35.94
    ("body_temp_f", 96.8, {}, "body_temp_c", LOW, "normal"),  # 36.0
    ("body_temp_f", 100.3, {}, "body_temp_c", LOW, "normal"),  # 37.94
    ("body_temp_f", 100.4, {}, "body_temp_c", HIGH, "severe_high"),  # 38.0: the fever line
    ("body_temp_f", 100.5, {}, "body_temp_c", HIGH, "severe_high"),  # 38.06
    # SpO2: High <95 | Normal >=95
    ("spo2", 94, {}, "spo2", HIGH, "severe_low"),
    ("spo2", 94.99, {}, "spo2", HIGH, "severe_low"),
    ("spo2", 95, {}, "spo2", LOW, "normal"),
    ("spo2", 100, {}, "spo2", LOW, "normal"),
    # Hemoglobin, trimester 1 (10 weeks): High <7 | Medium 7-10.9 | Normal >=11
    ("hemoglobin", 6.9, {"_weeks": 10}, "hemoglobin", HIGH, "severe_low"),
    ("hemoglobin", 7.0, {"_weeks": 10}, "hemoglobin", MEDIUM, "below_normal"),
    ("hemoglobin", 10.9, {"_weeks": 10}, "hemoglobin", MEDIUM, "below_normal"),
    ("hemoglobin", 11.0, {"_weeks": 10}, "hemoglobin", LOW, "normal"),
    # High side (WHO line for women, > 16.0 g/dL): Medium, never past it unchecked
    ("hemoglobin", 16.0, {"_weeks": 10}, "hemoglobin", LOW, "normal"),
    ("hemoglobin", 16.1, {"_weeks": 10}, "hemoglobin", MEDIUM, "above_normal"),
    ("hemoglobin", 18.0, {"_weeks": 10}, "hemoglobin", MEDIUM, "above_normal"),
    ("hemoglobin", 25.0, {"_weeks": 32}, "hemoglobin", MEDIUM, "above_normal"),
    ("hemoglobin", 16.1, {"_weeks": 20}, "hemoglobin", MEDIUM, "above_normal"),  # T2 keeps the high line
    ("hemoglobin", 16.1, {"_weeks": None}, "hemoglobin", MEDIUM, "above_normal"),
    # Hemoglobin, trimester 2 (20 weeks): Normal >=10.5
    ("hemoglobin", 6.9, {"_weeks": 20}, "hemoglobin", HIGH, "severe_low"),
    ("hemoglobin", 10.4, {"_weeks": 20}, "hemoglobin", MEDIUM, "below_normal"),
    ("hemoglobin", 10.5, {"_weeks": 20}, "hemoglobin", LOW, "normal"),
    # Trimester boundaries: 13 weeks is T1, 14 is T2, 27 is T2, 28 is T3
    ("hemoglobin", 10.7, {"_weeks": 13}, "hemoglobin", MEDIUM, "below_normal"),
    ("hemoglobin", 10.7, {"_weeks": 14}, "hemoglobin", LOW, "normal"),
    ("hemoglobin", 10.7, {"_weeks": 27}, "hemoglobin", LOW, "normal"),
    ("hemoglobin", 10.7, {"_weeks": 28}, "hemoglobin", MEDIUM, "below_normal"),
    # Unknown gestational age uses the more sensitive 11.0
    ("hemoglobin", 10.7, {"_weeks": None}, "hemoglobin", MEDIUM, "below_normal"),
    # Glucose, fasting: High <54 | Medium 54-69 | Normal 70-91 | Medium 92-125 | High >=126
    ("blood_glucose", 53, {"glucose_context": "fasting"}, "glucose_fasting", HIGH, "severe_low"),
    ("blood_glucose", 54, {"glucose_context": "fasting"}, "glucose_fasting", MEDIUM, "below_normal"),
    ("blood_glucose", 69, {"glucose_context": "fasting"}, "glucose_fasting", MEDIUM, "below_normal"),
    ("blood_glucose", 70, {"glucose_context": "fasting"}, "glucose_fasting", LOW, "normal"),
    ("blood_glucose", 91, {"glucose_context": "fasting"}, "glucose_fasting", LOW, "normal"),
    ("blood_glucose", 92, {"glucose_context": "fasting"}, "glucose_fasting", MEDIUM, "above_normal"),
    ("blood_glucose", 125, {"glucose_context": "fasting"}, "glucose_fasting", MEDIUM, "above_normal"),
    ("blood_glucose", 126, {"glucose_context": "fasting"}, "glucose_fasting", HIGH, "severe_high"),
    # 1 h post-meal: Normal 70-139 | Medium 140-199 | High >=200
    ("blood_glucose", 53, {"glucose_context": "post_meal_1h"}, "glucose_post_meal_1h", HIGH, "severe_low"),
    ("blood_glucose", 69, {"glucose_context": "post_meal_1h"}, "glucose_post_meal_1h", MEDIUM, "below_normal"),
    ("blood_glucose", 139, {"glucose_context": "post_meal_1h"}, "glucose_post_meal_1h", LOW, "normal"),
    ("blood_glucose", 140, {"glucose_context": "post_meal_1h"}, "glucose_post_meal_1h", MEDIUM, "above_normal"),
    ("blood_glucose", 199, {"glucose_context": "post_meal_1h"}, "glucose_post_meal_1h", MEDIUM, "above_normal"),
    ("blood_glucose", 200, {"glucose_context": "post_meal_1h"}, "glucose_post_meal_1h", HIGH, "severe_high"),
    # 2 h post-meal: Normal 70-119 | Medium 120-199 | High >=200
    ("blood_glucose", 119, {"glucose_context": "post_meal_2h"}, "glucose_post_meal_2h", LOW, "normal"),
    ("blood_glucose", 120, {"glucose_context": "post_meal_2h"}, "glucose_post_meal_2h", MEDIUM, "above_normal"),
    ("blood_glucose", 200, {"glucose_context": "post_meal_2h"}, "glucose_post_meal_2h", HIGH, "severe_high"),
    # Random and unknown share the random bands -- never the fasting ones
    ("blood_glucose", 120, {"glucose_context": "random"}, "glucose_random", LOW, "normal"),
    ("blood_glucose", 139, {"glucose_context": "unknown"}, "glucose_random", LOW, "normal"),
    ("blood_glucose", 140, {"glucose_context": "unknown"}, "glucose_random", MEDIUM, "above_normal"),
    ("blood_glucose", 200, {}, "glucose_random", HIGH, "severe_high"),
    ("blood_glucose", 53, {"glucose_context": "random"}, "glucose_random", HIGH, "severe_low"),
]


@pytest.mark.parametrize(("field", "value", "extra", "metric", "level", "band"), EDGES)
def test_every_band_edge(field, value, extra, metric, level, band):
    extra = dict(extra)
    weeks = extra.pop("_weeks", None)
    result = net.evaluate({field: value, **extra}, gestational_weeks=weeks)
    assert result["metrics"][metric]["level"] == level
    assert result["metrics"][metric]["band"] == band


def test_every_metric_has_a_named_source_on_every_checked_side():
    for rule in net.PLATFORM_RULES.values():
        if rule.severe_low is not None:
            assert rule.sources.get("severe_low"), rule.metric
        if rule.severe_high is not None:
            assert rule.sources.get("severe_high"), rule.metric
        for keys in rule.sources.values():
            assert all(key in net.SOURCES for key in keys)


def test_a_reason_names_metric_value_unit_band_rule_and_source():
    result = net.evaluate({"systolic_bp": 165, "diastolic_bp": 95})
    by_metric = {r["metric"]: r for r in result["reasons"]}
    sbp = by_metric["systolic_bp"]
    assert (sbp["value"], sbp["unit"], sbp["band"], sbp["level"]) == (165.0, "mmHg", "severe_high", HIGH)
    assert sbp["rule"] == "Systolic blood pressure >= 160 mmHg"
    assert "ACOG222" in sbp["source"]
    assert by_metric["diastolic_bp"]["level"] == MEDIUM


# ── Overall level ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"systolic_bp": 120, "diastolic_bp": 80, "heart_rate": 80}, LOW),
        ({"heart_rate": 110}, MEDIUM),  # one Medium
        ({"heart_rate": 110, "respiratory_rate": 25}, HIGH),  # two Mediums
        ({"heart_rate": 130}, HIGH),  # one High
        ({"spo2": 94, "heart_rate": 80}, HIGH),
        # Systolic and diastolic are ONE parameter: 145/95 is one Medium, not two.
        ({"systolic_bp": 145, "diastolic_bp": 95}, MEDIUM),
        ({"systolic_bp": 145, "diastolic_bp": 95, "heart_rate": 110}, HIGH),
        ({}, None),  # nothing checked is "not assessed", never Low
        ({"stress_score": 9}, None),
    ],
)
def test_overall_level(values, expected):
    assert net.evaluate(values)["level"] == expected


def test_missing_values_are_listed_and_never_read_as_low():
    result = net.evaluate({"systolic_bp": 120, "diastolic_bp": 80})
    assert result["completeness"] == net.PARTIAL
    assert set(result["missing"]) == {
        "heart_rate",
        "respiratory_rate",
        "body_temp_f",
        "spo2",
        "hemoglobin",
        "blood_glucose",
    }
    assert set(result["checked"]) == {"systolic_bp", "diastolic_bp"}
    assert net.evaluate({})["completeness"] == net.NONE


def test_complete_when_every_expected_input_is_present():
    result = net.evaluate(
        {
            "systolic_bp": 120,
            "diastolic_bp": 80,
            "heart_rate": 80,
            "respiratory_rate": 16,
            "body_temp_f": 98.6,
            "spo2": 98,
            "hemoglobin": 12,
            "blood_glucose": 85,
            "glucose_context": "fasting",
        },
        gestational_weeks=20,
    )
    assert result["completeness"] == net.COMPLETE
    assert result["level"] == LOW
    assert result["missing"] == []


# ── Custom bounds ───────────────────────────────────────────────────────────


def test_custom_bound_moves_the_normal_range_but_not_the_severe_lines():
    bounds = {"systolic_bp": {"normal_min": 95, "normal_max": 150, "source_level": "patient"}}
    assert net.evaluate({"systolic_bp": 145}, bounds=bounds)["level"] == LOW
    assert net.evaluate({"systolic_bp": 155}, bounds=bounds)["level"] == MEDIUM
    assert net.evaluate({"systolic_bp": 160}, bounds=bounds)["level"] == HIGH
    assert net.evaluate({"systolic_bp": 92}, bounds=bounds)["level"] == MEDIUM
    assert net.evaluate({"systolic_bp": 89}, bounds=bounds)["level"] == HIGH
    reason = net.evaluate({"systolic_bp": 155}, bounds=bounds)["reasons"][0]
    assert reason["bound_source"] == "patient"
    assert reason["source"] == "patient data bound"


def test_platform_bound_entry_is_ignored_in_favour_of_the_rule():
    bounds = {"hemoglobin": {"normal_min": 11.0, "normal_max": None, "source_level": "platform"}}
    # Trimester 2 still uses 10.5 when the bound is only the platform default.
    assert net.evaluate({"hemoglobin": 10.6}, gestational_weeks=20, bounds=bounds)["level"] == LOW


@pytest.mark.parametrize(
    ("metric", "normal_min", "normal_max", "ok"),
    [
        ("systolic_bp", 90, 159, True),
        ("systolic_bp", 89, 139, False),  # below the severe low line
        ("systolic_bp", 100, 160, False),  # at the >=160 severe line
        ("systolic_bp", 100, 159.99, True),
        ("heart_rate", 40, 120, True),  # >120 is severe, so 120 itself may be normal
        ("heart_rate", 40, 121, False),
        ("body_temp_c", 35, 37.99, True),
        ("body_temp_c", 35, 38, False),  # 38.0 is the fever line itself (>= since 21 Dec 2026)
        ("diastolic_bp", 60, 89, True),
        ("diastolic_bp", 57, 109, True),
        ("diastolic_bp", None, 109, False),  # the low side is checked now: min required
        ("diastolic_bp", 50, 89, False),  # no severe line below: may not loosen past 57
        ("diastolic_bp", 60, 110, False),
        ("hemoglobin", 7.0, 16.0, True),
        ("hemoglobin", 10, 15, True),  # narrowing is allowed
        ("hemoglobin", 6.9, 16.0, False),
        ("hemoglobin", 7.0, None, False),  # the high side is checked now: max required
        ("hemoglobin", 11, 17, False),  # no severe line above: may not loosen past 16.0
        ("spo2", 95, None, True),
        ("spo2", 94, None, False),
        ("spo2", None, None, False),  # checked side required
        ("glucose_fasting", 54, 125, True),
        ("glucose_fasting", 54, 126, False),
        ("systolic_bp", 130, 120, False),  # min above max
        ("not_a_metric", 1, 2, False),
    ],
)
def test_validate_custom_bounds(metric, normal_min, normal_max, ok):
    assert (net.validate_custom_bounds(metric, normal_min, normal_max) == []) is ok


def test_a_custom_bound_saved_before_a_side_was_checked_keeps_the_platform_line():
    # Hemoglobin rows saved when only the low side was checked have normal_max
    # NULL. That NULL must not silence the new high line for that hospital.
    bounds = {"hemoglobin": {"normal_min": 10.0, "normal_max": None, "source_level": "organization"}}
    assert net.evaluate({"hemoglobin": 10.5}, gestational_weeks=32, bounds=bounds)["level"] == LOW
    result = net.evaluate({"hemoglobin": 25}, gestational_weeks=32, bounds=bounds)
    assert result["level"] == MEDIUM
    assert result["metrics"]["hemoglobin"]["normal_max"] == net.HB_HIGH_NORMAL_MAX
    old_diastolic = {"diastolic_bp": {"normal_min": None, "normal_max": 85, "source_level": "patient"}}
    assert net.evaluate({"systolic_bp": 115, "diastolic_bp": 25}, bounds=old_diastolic)["level"] == MEDIUM


def test_every_checked_side_says_where_its_line_comes_from():
    for rule in net.PLATFORM_RULES.values():
        if rule.normal_min is not None and rule.severe_low is None:
            assert rule.sources.get("medium_low"), rule.metric
        if rule.normal_max is not None and rule.severe_high is None:
            assert rule.sources.get("medium_high"), rule.metric


def test_carried_forward_values_are_marked_on_their_reason():
    carried = {"hemoglobin": {"measured_at": "2026-11-01T09:00:00+00:00", "reading_id": "x"}}
    result = net.evaluate({"hemoglobin": 9.0}, gestational_weeks=30, carried_forward=carried)
    reason = result["reasons"][0]
    assert reason["carried_forward"] is True
    assert reason["measured_at"] == "2026-11-01T09:00:00+00:00"


def test_reference_table_lists_every_metric_with_sources():
    table = net.reference_table()
    assert {row["metric"] for row in table["metrics"]} == set(net.PLATFORM_RULES)
    statuses = {s["key"]: s["status"] for s in table["sources"]}
    assert statuses["WHO-DIP-200"] == "UNVERIFIED"
    assert "obstetrician" in table["disclaimer"]
