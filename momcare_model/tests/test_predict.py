"""predict() on the shipped v1 artifact: when it may answer, and when its
answer is outside what it was trained on. Runs the real model, no mocks."""

from __future__ import annotations

import pytest

from momcare_model.predict import predict, training_ranges

ORDINARY = {
    "age": 27,
    "systolic_bp": 115,
    "diastolic_bp": 75,
    "body_temp_f": 98.4,
    "heart_rate": 82,
    "hemoglobin": 12.0,
    "blood_glucose": 85,
    "stress_score": 3,
    "phys_activity_score": 5,
}


@pytest.mark.parametrize(
    "vitals",
    [
        {},
        {"age": 27},  # age comes from her date of birth, so it is always there
        {"age": 40},
        {"age": 27, "stress_score": 9},
        {"age": 27, "stress_score": 2, "phys_activity_score": 8},
    ],
)
def test_no_answer_without_a_measured_vital(vitals):
    # With only age and the wellness scores, every vital would be filled from
    # training medians and the model would return a made-up level with a
    # confident score (age 27 alone came back "low" at 0.82).
    assert predict(vitals) is None


def test_an_ordinary_reading_is_inside_the_training_range():
    result = predict(ORDINARY)
    assert result is not None
    assert result["out_of_range"] == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("hemoglobin", 25),
        ("hemoglobin", 3),
        ("diastolic_bp", 25),
        ("diastolic_bp", 105),
        ("heart_rate", 200),
        ("body_temp_f", 110),
        ("blood_glucose", 700),
    ],
)
def test_values_the_model_never_saw_are_named(field, value):
    result = predict({**ORDINARY, field: value})
    assert result is not None
    assert result["out_of_range"] == [field]


def test_training_ranges_cover_every_measured_feature_and_are_read_from_the_artifact():
    ranges = training_ranges()
    assert ranges["hemoglobin"] == (3.9, 19.0)
    assert ranges["diastolic_bp"] == (30.0, 100.0)
    assert "age" in ranges
