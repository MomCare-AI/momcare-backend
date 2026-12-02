"""Phase 15: the agreement statistics and the window-rule replay -- no database.

Synthetic and simulator recordings only: the measurement on real band data has
not been done (no hardware); these tests prove the tool computes what the
server's window rule would store.
"""

import csv
import io
import json
from datetime import UTC, datetime, timedelta

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from momcare_platform.modules.pregnancy.vitals import calibration, window_replay
from momcare_platform.modules.pregnancy.vitals.agreement import agreement, percentile

START = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)  # on a 5-minute boundary


def _csv(rows: list[dict]) -> str:
    columns = sorted({key for row in rows for key in row}, key=lambda k: (k != "timestamp", k))
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ("" if v is None else v) for k, v in row.items()})
    return out.getvalue()


# -- agreement ---------------------------------------------------------------


def test_agreement_is_device_minus_reference_with_bland_altman_limits():
    stats = agreement([2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0])
    # mean 5, sample SD = sqrt(32/7) = 2.138
    assert stats["n"] == 8 and stats["bias"] == 5.0 and stats["sd"] == 2.14
    assert stats["loa_lower"] == round(5 - 1.96 * 2.13809, 2)
    assert stats["loa_upper"] == round(5 + 1.96 * 2.13809, 2)
    assert stats["mean_abs_diff"] == 5.0
    assert stats["within"] == {"5": 75.0, "10": 100.0, "15": 100.0}


def test_agreement_never_invents_a_spread():
    assert agreement([])["bias"] is None and agreement([])["sd"] is None
    one = agreement([3.0])
    assert one["bias"] == 3.0 and one["sd"] is None and one["loa_lower"] is None


def test_percentile_is_a_value_that_occurred():
    assert percentile([5.0, 1.0, 3.0, 2.0, 4.0], 0.10) == 1.0
    assert percentile([5.0, 1.0, 3.0, 2.0, 4.0], 0.5) == 3.0
    assert percentile([], 0.5) is None


# -- ISO 81060-2 criterion 1 ----------------------------------------------------


@pytest.mark.parametrize(
    ("bias", "sd", "met"),
    [(5.0, 8.0, True), (-5.0, 8.0, True), (5.01, 7.0, False), (0.0, 8.01, False), (-4.0, 3.0, True)],
)
def test_criterion_1_boundaries(bias, sd, met):
    verdict = calibration.iso_81060_2_criterion_1(
        {"bias": bias, "sd": sd}, pairs=calibration.MIN_PAIRS, subjects=calibration.MIN_SUBJECTS
    )
    assert verdict["met"] is met


@pytest.mark.parametrize(
    ("pairs", "subjects"),
    [(calibration.MIN_PAIRS - 1, 100), (400, calibration.MIN_SUBJECTS - 1), (3, 1)],
)
def test_criterion_1_is_never_judged_below_the_minimum_sample(pairs, subjects):
    verdict = calibration.iso_81060_2_criterion_1({"bias": 0.0, "sd": 1.0}, pairs=pairs, subjects=subjects)
    assert verdict["met"] is None and "Not judged" in verdict["reason"]


# -- replay ------------------------------------------------------------------


def test_the_papers_example_measured_median_beats_mean():
    # 200 s at 84 bpm and 100 s of artefact at 109.5, reference 84 throughout:
    # the median's error is 0, the mean's is 8.5 -- the paper's 84 vs 92.5.
    rows = window_replay.synthetic_rows(START, 300, heart_rate=lambda i: 84.0 if i < 200 else 109.5)
    report = window_replay.replay(window_replay.load_csv(_csv(rows)))

    hr = report["vitals"]["heart_rate"]
    assert (hr["windows"], hr["passing"], hr["coverage_pct"]) == (1, 1, 100.0)
    ref = hr["reference"]
    assert ref["windows_compared"] == 1
    assert ref["window_median_minus_reference"]["bias"] == 0.0
    assert ref["window_mean_minus_reference"]["bias"] == 8.5
    assert report["window_quality"] == {"complete": 1}
    # No reference column for the other vitals: no comparison is invented.
    assert "reference" not in report["vitals"]["spo2"]


def test_149_usable_seconds_fail_and_150_pass_as_on_the_server():
    rows = window_replay.synthetic_rows(START, 600, dropout=lambda i: (i < 300 and i >= 149) or (i >= 450))
    report = window_replay.replay(window_replay.load_csv(_csv(rows)))
    hr = report["vitals"]["heart_rate"]
    assert hr["windows"] == 2 and hr["passing"] == 1
    assert hr["usable_seconds"]["min"] == 149 and hr["usable_seconds"]["max"] == 150
    assert hr["threshold_sweep"] == {"100": 2, "150": 1, "200": 0, "250": 0}
    assert report["window_quality"] == {"empty": 1, "complete": 1}


def test_implausible_seconds_are_dropped_and_counted():
    rows = window_replay.synthetic_rows(START, 300, heart_rate=lambda i: 400.0 if i < 20 else 84.0)
    hr = window_replay.replay(window_replay.load_csv(_csv(rows)))["vitals"]["heart_rate"]
    assert hr["implausible_samples"] == 20 and hr["usable_seconds"]["min"] == 280


def test_partial_windows_at_the_edges_are_not_counted_as_dropouts():
    rows = window_replay.synthetic_rows(START + timedelta(seconds=120), 900)  # starts mid-window
    clock = window_replay.replay(window_replay.load_csv(_csv(rows)))
    assert clock["windows"] == {"full": 2, "edge_excluded": 2}
    assert clock["vitals"]["heart_rate"]["coverage_pct"] == 100.0
    first = window_replay.replay(window_replay.load_csv(_csv(rows)), align=window_replay.ALIGN_FIRST)
    assert first["windows"] == {"full": 3, "edge_excluded": 0}


def test_temperature_stays_in_celsius_for_the_comparison():
    rows = window_replay.synthetic_rows(START, 300, reference=False)
    for row in rows:
        row["ref_temperature"] = 36.5
    temp = window_replay.replay(window_replay.load_csv(_csv(rows)))["vitals"]["temperature"]
    assert temp["unit"] == "degC"
    assert temp["reference"]["window_median_minus_reference"]["bias"] == 0.3


def test_epoch_timestamps_json_duplicates_and_unreadable_values():
    epoch = int(START.timestamp())
    rows = [{"timestamp": epoch + i, "heart_rate": 80, "spo2": "x", "battery": 50} for i in range(300)]
    rows.append({"timestamp": epoch + 5, "heart_rate": 200})  # a second sample in second 5: dropped
    recording = window_replay.load_json(json.dumps({"rows": rows}))
    report = window_replay.replay(recording, per_window=True)
    assert report["recording"]["duplicate_seconds"] == 1
    assert report["recording"]["unparseable_values"] == 300
    assert report["recording"]["ignored_columns"] == ["battery"]
    assert report["vitals"]["heart_rate"]["passing"] == 1
    assert report["per_window"][0]["vitals"]["heart_rate"]["median"] == 80.0
    assert report["vitals"]["spo2"]["passing"] == 0


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("time,heart_rate\n1,80\n", "timestamp"),
        ("timestamp,heart_rate\n2026-11-30T10:00:00,80\n", "time zone"),
        ("timestamp,heart_rate\nyesterday,80\n", "neither ISO"),
        ("timestamp,heart_rate\n", "no rows"),
    ],
)
def test_unreadable_recordings_are_refused(text, message):
    with pytest.raises(window_replay.RecordingError, match=message):
        window_replay.load_csv(text)


def test_the_command_replays_a_simulator_recording_end_to_end(tmp_path):
    path = tmp_path / "sim.csv"
    out = io.StringIO()
    call_command("replay_band_recording", "--write-simulated", str(path), "--scenario", "sensor_dropout", stdout=out)
    assert "Synthetic data" in out.getvalue()

    out = io.StringIO()
    call_command("replay_band_recording", str(path), "--json", stdout=out)
    report = json.loads(out.getvalue())
    assert report["windows"]["full"] == 12
    # The simulator's dropout scenario loses half its windows' streams.
    assert 0 < report["vitals"]["heart_rate"]["passing"] < 12

    out = io.StringIO()
    call_command("replay_band_recording", str(path), stdout=out)
    assert "windows pass" in out.getvalue()

    with pytest.raises(CommandError):
        call_command("replay_band_recording", str(tmp_path / "missing.csv"))
