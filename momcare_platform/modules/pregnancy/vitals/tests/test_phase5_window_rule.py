"""The 5-minute window rule and the batch shape (Phase 5) -- no database."""

import statistics
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from momcare_platform.modules.pregnancy.vitals import ingestion, simulator
from momcare_platform.modules.pregnancy.vitals.ingestion import (
    MIN_USABLE_SAMPLES,
    STREAM_LIMITS,
    ParsedWindow,
    WindowPayloadError,
    parse_batch,
    summarise_window,
    window_value,
)
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

START = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
HR_LOW, HR_HIGH = STREAM_LIMITS["heart_rate"]


def test_the_papers_example_median_84_not_mean_92_5():
    # 200 seconds at 84 bpm and 100 seconds of motion artefact at 109.5:
    # the mean is dragged to 92.5, the median stays on her real rate.
    series = [84.0] * 200 + [109.5] * 100
    assert len(series) == 300
    assert statistics.mean(series) == 92.5

    median, counts = window_value(series, HR_LOW, HR_HIGH)

    assert median == 84.0
    assert counts == {"slots": 300, "received": 300, "usable": 300, "implausible": 0, "used": True}


def test_fewer_than_150_usable_seconds_give_no_value():
    series = [80.0] * (MIN_USABLE_SAMPLES - 1) + [None] * (300 - MIN_USABLE_SAMPLES + 1)
    median, counts = window_value(series, HR_LOW, HR_HIGH)
    assert median is None
    assert counts["usable"] == 149 and counts["used"] is False

    series = [80.0] * MIN_USABLE_SAMPLES + [None] * 150
    assert window_value(series, HR_LOW, HR_HIGH)[0] == 80.0


def test_implausible_values_are_dropped_before_counting():
    # 149 real seconds plus 151 impossible ones: not enough to use.
    median, counts = window_value([80.0] * 149 + [999.0] * 151, HR_LOW, HR_HIGH)
    assert median is None
    assert counts["implausible"] == 151 and counts["received"] == 300

    # The impossible ones never pull the median either.
    median, _ = window_value([80.0] * 160 + [999.0] * 140, HR_LOW, HR_HIGH)
    assert median == 80.0


def _window(**kw) -> ParsedWindow:
    return ParsedWindow(window_start=START, samples=kw.pop("samples", {}), bp=kw.pop("bp", []), **kw)


def test_temperature_arrives_in_celsius_and_is_stored_in_fahrenheit():
    out = summarise_window(_window(samples={"temperature": [37.0] * 300}))
    assert out["values"]["body_temp_f"] == Decimal("98.6")


def test_blood_pressure_is_the_last_valid_pair_inside_the_window():
    bp = [
        {"systolic": 120, "diastolic": 80, "measured_at": (START + timedelta(seconds=30)).isoformat()},
        {"systolic": 150, "diastolic": 95, "measured_at": (START + timedelta(seconds=200)).isoformat()},
        # Later, but systolic below diastolic: not a blood pressure.
        {"systolic": 70, "diastolic": 90, "measured_at": (START + timedelta(seconds=250)).isoformat()},
        # Later still, but outside the window.
        {"systolic": 130, "diastolic": 85, "measured_at": (START + timedelta(seconds=400)).isoformat()},
    ]
    out = summarise_window(_window(bp=bp))
    assert out["values"]["systolic_bp"] == Decimal("150")
    assert out["values"]["diastolic_bp"] == Decimal("95")
    assert out["sample_counts"]["bp"]["valid"] == 2


def test_window_quality_says_how_much_was_usable():
    full = {name: [STREAM_LIMITS[name][0] + 1] * 300 for name in STREAM_LIMITS}
    assert summarise_window(_window(samples=full))["window_quality"] == VitalReading.QUALITY_COMPLETE
    assert (
        summarise_window(_window(samples={"heart_rate": [80] * 300}))["window_quality"] == VitalReading.QUALITY_PARTIAL
    )
    assert (
        summarise_window(_window(samples={"heart_rate": [80] * 10}, stress_score=4))["window_quality"]
        == VitalReading.QUALITY_INSUFFICIENT
    )
    assert summarise_window(_window(samples={"heart_rate": [None] * 300}))["window_quality"] == (
        VitalReading.QUALITY_EMPTY
    )


def test_scores_out_of_range_are_dropped_and_steps_sleep_kept_for_display():
    out = summarise_window(_window(stress_score=11, activity_score=6, steps=420, sleep_minutes=5))
    assert "stress_score" not in out["values"]
    assert out["values"]["phys_activity_score"] == Decimal("6")
    assert out["values"]["steps"] == 420 and out["values"]["sleep_minutes"] == 5


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({}, "windows"),
        ({"windows": []}, "between 1 and 12"),
        ({"windows": [{"window_start": START.isoformat()}] * 13}, "between 1 and 12"),
        ({"windows": [{"window_start": "2026-11-30T10:00:00"}]}, "time zone"),
        ({"windows": [{"window_start": START.isoformat(), "samples": {"heart_rate": [80] * 301}}]}, "at most 300"),
        ({"windows": [{"window_start": START.isoformat(), "samples": {"heart_rate": ["80"]}}]}, "only numbers"),
        ({"windows": [{"window_start": START.isoformat(), "samples": {"heart_rate": [True]}}]}, "only numbers"),
        ({"windows": [{"window_start": START.isoformat(), "samples": {"glucose": [80]}}]}, "unknown vital"),
        ({"windows": [{"window_start": START.isoformat(), "patient": "x"}]}, "unknown field"),
        ({"windows": [{"window_start": START.isoformat()}, {"window_start": START.isoformat()}]}, "twice"),
        ({"windows": [{"window_start": START.isoformat(), "bp": [{"systolic": 120}]}]}, "measured_at"),
    ],
)
def test_a_malformed_batch_is_refused_whole(body, message):
    with pytest.raises(WindowPayloadError, match=message):
        parse_batch(body)


def test_the_simulator_scenarios_produce_valid_batches():
    end = datetime(2026, 11, 30, 12, 3, tzinfo=UTC)
    for scenario in simulator.SCENARIOS:
        windows = simulator.generate(scenario, 30, end=end)
        assert len(windows) == 30
        plan = simulator.upload_plan(scenario, windows)
        sent = [w["window_start"] for batch in plan for w in batch]
        assert set(sent) == {w["window_start"] for w in windows}
        for batch in plan:
            assert len(parse_batch({"windows": batch})) <= ingestion.MAX_WINDOWS_PER_BATCH
    # The last window ends on the last whole five minutes before "end".
    assert simulator.window_starts(1, end=end)[0] == datetime(2026, 11, 30, 11, 55, tzinfo=UTC)
    # Offline buffering re-sends its last batch, as a flaky network does.
    plan = simulator.upload_plan("offline_buffering", simulator.generate("offline_buffering", 30, end=end))
    assert plan[-1] == plan[-2]
