"""The display labels against the safety net, over every value the platform accepts.

A label is a description, not a verdict, but it must never contradict the
verdict in the reassuring direction: a vital the safety net scores Medium or
High may not be labelled "Normal". A haemoglobin of 25 g/dL shown as "Normal"
beside a Low risk was the bug that started this file.
"""

from __future__ import annotations

import pytest

from momcare_model import clinical_categories as cc
from momcare_model import safety_net as net


def _steps(low: float, high: float, step: float) -> list[float]:
    count = round((high - low) / step)
    return [round(low + i * step, 2) for i in range(count + 1)]


def _level(metric: str, value: float, weeks: int | None = None) -> str:
    rule = net.platform_rule(metric, weeks)
    return net.classify(rule, value, *rule.as_bounds())[0]


def _never_normal_when_raised(values, label, level):
    wrong = [(v, label(v), level(v)) for v in values if label(v) == "Normal" and level(v) != net.LOW]
    assert wrong == []


def test_blood_pressure_label_is_never_normal_when_the_net_raised_it():
    _never_normal_when_raised(range(50, 301), lambda v: cc.bp_category(v, 70), lambda v: _level("systolic_bp", v))
    _never_normal_when_raised(
        _steps(20, 114, 0.5), lambda v: cc.bp_category(115, v), lambda v: _level("diastolic_bp", v)
    )


def test_heart_rate_and_temperature_labels_are_never_normal_when_raised():
    _never_normal_when_raised(range(20, 251), cc.heart_rate_category, lambda v: _level("heart_rate", v))
    _never_normal_when_raised(
        _steps(80, 115, 0.1),
        cc.temperature_category,
        lambda v: _level("body_temp_c", net.fahrenheit_to_celsius(v)),
    )


@pytest.mark.parametrize("context", net.GLUCOSE_CONTEXTS)
def test_glucose_label_follows_the_net_for_every_context(context):
    metric = net.GLUCOSE_METRIC_BY_CONTEXT[context]
    for value in range(20, 801):
        label = cc.glucose_category(value, context)
        level = _level(metric, value)
        band = net.classify(net.PLATFORM_RULES[metric], value, *net.PLATFORM_RULES[metric].as_bounds())[1]
        expected = "Low" if band in ("severe_low", "below_normal") else "High" if level != net.LOW else "Normal"
        assert (value, label) == (value, expected)


@pytest.mark.parametrize("weeks", [None, 10, 20, 32])
def test_hemoglobin_label_follows_the_net_in_every_trimester(weeks):
    _never_normal_when_raised(
        _steps(2, 25, 0.1),
        lambda v: cc.hemoglobin_category(v, weeks),
        lambda v: _level("hemoglobin", v, weeks),
    )
    # ...and never calls a value anaemic that WHO's line for her trimester calls normal.
    for value in _steps(2, 25, 0.1):
        if _level("hemoglobin", value, weeks) == net.LOW:
            assert cc.hemoglobin_category(value, weeks) == "Normal", value


@pytest.mark.parametrize(
    ("value", "weeks", "label"),
    [
        (6.9, 32, "Severe Anemia"),
        (7.0, 32, "Moderate Anemia"),
        (9.9, 32, "Moderate Anemia"),
        (10.0, 32, "Mild Anemia"),
        (10.9, 32, "Mild Anemia"),
        (11.0, 32, "Normal"),
        # Trimester 2 (WHO 2024 Table 3): mild 9.5-10.4, moderate 7.0-9.4, normal >= 10.5
        (9.4, 20, "Moderate Anemia"),
        (9.5, 20, "Mild Anemia"),
        (10.5, 20, "Normal"),
        (10.7, None, "Mild Anemia"),  # unknown age uses the more sensitive 11.0 line
        (16.0, 32, "Normal"),
        (16.1, 32, "High"),
        (25.0, 20, "High"),
        (None, 20, ""),
    ],
)
def test_hemoglobin_bands(value, weeks, label):
    assert cc.hemoglobin_category(value, weeks) == label


@pytest.mark.parametrize(
    ("value", "context", "label"),
    [
        (40, "fasting", "Low"),
        (69, "random", "Low"),
        (70, "random", "Normal"),
        (91, "fasting", "Normal"),
        (92, "fasting", "High"),
        (130, "post_meal_1h", "Normal"),  # was "Diabetes" for an ordinary after-meal value
        (130, None, "Normal"),  # unknown timing uses the random bands
        (140, "random", "High"),
        (119, "post_meal_2h", "Normal"),
        (120, "post_meal_2h", "High"),
        (None, "fasting", ""),
    ],
)
def test_glucose_bands(value, context, label):
    assert cc.glucose_category(value, context) == label


@pytest.mark.parametrize(
    ("systolic", "diastolic", "label"),
    [
        (85, 60, "Hypotensive"),
        (95, 65, "Low"),
        (115, 56, "Low"),
        (115, 57, "Normal"),
        (135, 50, "Low"),  # the raised side is the low diastolic, not the Stage 1 systolic
        (145, 95, "Stage 2"),
        (185, 125, "Hypertensive Crisis"),
    ],
)
def test_blood_pressure_bands(systolic, diastolic, label):
    assert cc.bp_category(systolic, diastolic) == label


def test_every_label_a_function_returns_is_a_listed_band():
    seen = {
        "bp_category": {cc.bp_category(s, d) for s in range(50, 301, 5) for d in range(20, 200, 3) if d < s},
        "heart_rate_category": {cc.heart_rate_category(v) for v in range(20, 251)},
        "temperature_category": {cc.temperature_category(v) for v in _steps(80, 115, 0.1)},
        "glucose_category": {cc.glucose_category(v, c) for v in range(20, 801) for c in net.GLUCOSE_CONTEXTS},
        "hemoglobin_category": {cc.hemoglobin_category(v, w) for v in _steps(2, 25, 0.1) for w in (None, 10, 20)},
    }
    for key, labels in seen.items():
        assert labels <= set(cc.CATEGORY_BANDS[key]["bands"]), key


def test_categorize_passes_the_trimester_and_the_glucose_timing_through():
    out = cc.categorize(
        {"hemoglobin": 10.6, "blood_glucose": 130, "glucose_context": "post_meal_1h"}, gestational_weeks=20
    )
    assert (out["hemoglobin_category"], out["glucose_category"]) == ("Normal", "Normal")
