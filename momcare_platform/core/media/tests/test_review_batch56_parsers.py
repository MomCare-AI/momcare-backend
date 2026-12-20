"""Review batch 56: report rows that only look like her haemoglobin or her glucose."""

import pytest

from momcare_platform.core.media.ocr.engine import OCRLine
from momcare_platform.core.media.ocr.parsers import parse_lab_report


def _read(text):
    result = parse_lab_report([OCRLine(text, 0.99, 1, [10, 20, 400, 35])])
    return [(r["analyte"], float(r["value"])) for r in result["results"]]


@pytest.mark.parametrize(
    "text",
    [
        "Hb A2 2.8 %",
        "Hb-A2 3.1 %",
        "HbA2 2.9 %",
        "Hemoglobin A2 2.9 %",
        "Hb S 12.0 %",
        "Hb F 0.5 %",
        "Hb A 97 %",
        "Hb A1 96.5 %",
        "Haemoglobin Electrophoresis 2.8",
    ],
)
def test_a_haemoglobin_type_is_never_her_haemoglobin(text):
    assert not [r for r in _read(text) if r[0] == "hemoglobin"]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Glucose 1 hour 180 mg/dL", 180.0),
        ("Blood Sugar 2 hrs after meal 160 mg/dl", 160.0),
        ("Glucose Tolerance Test 2 hr 160 mg/dl", 160.0),
        ("Glucose 120 min 140 mg/dL", 140.0),
    ],
)
def test_the_hours_of_a_timed_glucose_are_never_her_value(text, value):
    # The printed value is read, with its timing not stated (as for "2 hr PP" before).
    assert _read(text) == [("glucose", value)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hb 11.2 gm/dl", ("hemoglobin", 11.2)),
        ("Hemoglobin (g/dl) 10.4", ("hemoglobin", 10.4)),
        ("Hemoglobin A1c 6.2 %", ("hba1c", 6.2)),
        ("Blood Glucose (Random) 120 mg/dL", ("random_glucose", 120.0)),
        ("Fasting Blood Sugar 92 mg/dL", ("fasting_glucose", 92.0)),
        ("Glucose 95 mg/dL 70 - 140", ("glucose", 95.0)),
    ],
)
def test_ordinary_rows_are_still_read(text, expected):
    assert expected in _read(text)
