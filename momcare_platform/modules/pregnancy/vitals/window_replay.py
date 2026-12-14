"""Measure the 5-minute window rule on a raw per-second recording (Phase 15).

The paper behind MomCare's band design takes one value per vital per 300-second
window -- the median of the usable seconds, and only when at least 150 of the
300 are usable -- and states that this rule was never tested on band data.
This module replays a raw recording through the **same functions the server
runs on every upload** (``ingestion.window_value`` and
``ingestion.summarise_window``), so what it reports is what production would
have stored, and answers:

- **coverage**: of the windows the recording spans, how many give a value per
  vital (>= 150 of 300 usable), and how the usable count is distributed;
- **threshold sensitivity**: how many windows would pass at 100 / 150 / 200 /
  250 usable seconds (whether 150 is the right line is a question for the data);
- **error**, when the recording carries a reference column (``ref_<vital>``,
  e.g. a chest-strap ECG or a bedside monitor recorded second by second):
  window median minus the reference's own window median, and the same for the
  window *mean* -- the paper's reason for the median (84 vs 92.5 bpm) measured
  on real seconds instead of an example.

Recording format (CSV with a header row, or JSON: a list of objects, or
``{"rows": [...]}``, with the same keys):

=================== ==========================================================
``timestamp``       ISO 8601 with a time zone (``2026-12-01T09:00:01+05:00``)
                    or Unix epoch seconds (``1764561601``). Required.
``heart_rate``      bpm, as the band reports it each second
``spo2``            %
``temperature``     degrees **Celsius** (the band's unit; stored as F)
``respiratory_rate`` breaths/min
``ref_<vital>``     the reference device's value for that second (optional)
=================== ==========================================================

An empty cell, ``null``, ``NA`` or ``NaN`` is a missing second. Other columns
are ignored (listed in the report). Blood pressure is not part of the replay:
it is a spot measurement, compared against a cuff instead (``calibration.py``).

Only windows the recording covers from start to end count towards coverage;
the partial windows at either edge are counted separately, so a recording that
starts mid-window does not look like a band that dropped data.

Tested on synthetic and simulator data only. **The measurement on real band
recordings has not been done** (no hardware in Phase 15): see the design doc
and ``docs/band-hardware-runbook.md``.
"""

from __future__ import annotations

import csv
import io
import json
import math
import statistics
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from momcare_platform.modules.pregnancy.vitals import ingestion
from momcare_platform.modules.pregnancy.vitals.agreement import agreement, percentile

VITALS = tuple(ingestion.STREAM_LIMITS)  # heart_rate, spo2, temperature, respiratory_rate
REFERENCE_PREFIX = "ref_"
THRESHOLDS = (100, 150, 200, 250)
ALIGN_CLOCK = "clock"  # windows start on multiples of 5 minutes (UTC)
ALIGN_FIRST = "first"  # windows start at the recording's first second
MISSING = {"", "null", "none", "na", "nan", "n/a"}
UNITS = {"heart_rate": "bpm", "spo2": "%", "temperature": "degC", "respiratory_rate": "breaths/min"}


class RecordingError(ValueError):
    """The file cannot be read as a recording."""


# The band's clock, as ingestion accepts it: 2000-01-01 .. 2100-01-01 UTC.
# Outside it the value is almost always milliseconds read as seconds.
EARLIEST_SECOND = 946_684_800
LATEST_SECOND = 4_102_444_800
# One recording spans at most this long: past it the replay would build
# millions of windows (seconds and milliseconds mixed in one file).
MAX_SPAN_SECONDS = 31 * 24 * 3600


@dataclass
class Recording:
    # epoch second -> {column: value or None}
    seconds: dict[int, dict[str, float | None]] = field(default_factory=dict)
    rows: int = 0
    duplicate_seconds: int = 0
    unparseable_values: int = 0
    ignored_columns: list[str] = field(default_factory=list)
    has_reference: dict[str, bool] = field(default_factory=dict)


def _timestamp(raw) -> int:
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        try:
            value = float(raw)
        except OverflowError as exc:
            raise RecordingError("a timestamp is too large to be a time") from exc
    else:
        text = str(raw or "").strip()
        if not text:
            raise RecordingError("a row has no timestamp")
        try:
            value = float(text)
        except ValueError:
            try:
                moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError as exc:
                raise RecordingError(f"timestamp {text!r} is neither ISO 8601 nor epoch seconds") from exc
            if moment.tzinfo is None:
                raise RecordingError(f"timestamp {text!r} has no time zone") from None
            value = moment.timestamp()
    if not math.isfinite(value):
        raise RecordingError("a timestamp is not a finite number")
    if not EARLIEST_SECOND <= value < LATEST_SECOND:
        raise RecordingError(
            f"timestamp {raw!r} is outside 2000-2100; epoch values must be in seconds, not milliseconds"
        )
    return math.floor(value)


def _value(raw, recording: Recording) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        recording.unparseable_values += 1
        return None
    if isinstance(raw, int | float):
        try:
            value = float(raw)
        except OverflowError:
            recording.unparseable_values += 1
            return None
    else:
        text = str(raw).strip()
        if text.lower() in MISSING:
            return None
        try:
            value = float(text)
        except ValueError:
            recording.unparseable_values += 1
            return None
    if not math.isfinite(value):
        return None
    return value


def _build(rows: Iterable[dict]) -> Recording:
    recording = Recording()
    known = {"timestamp", *VITALS, *(REFERENCE_PREFIX + v for v in VITALS)}
    ignored: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise RecordingError("every row must be an object with named columns")
        recording.rows += 1
        # csv.DictReader files cells past the header under the key None
        # (a trailing comma): not a column name.
        ignored |= {key for key in row if key is not None} - known
        second = _timestamp(row.get("timestamp"))
        if second in recording.seconds:
            # Two samples in one second: the first is kept, as a band SDK
            # delivering per-second values would.
            recording.duplicate_seconds += 1
            continue
        values: dict[str, float | None] = {}
        for name in VITALS:
            values[name] = _value(row.get(name), recording)
            ref = REFERENCE_PREFIX + name
            if ref in row:
                values[ref] = _value(row.get(ref), recording)
                recording.has_reference[name] = True
        recording.seconds[second] = values
    if not recording.seconds:
        raise RecordingError("the recording has no rows")
    if max(recording.seconds) - min(recording.seconds) > MAX_SPAN_SECONDS:
        raise RecordingError("the recording spans more than 31 days; replay one wear period at a time")
    recording.ignored_columns = sorted(ignored)
    return recording


def load_csv(text: str) -> Recording:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "timestamp" not in reader.fieldnames:
        raise RecordingError("the CSV needs a header row with a 'timestamp' column")
    return _build(reader)


def load_json(text: str) -> Recording:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise RecordingError("the file is not valid JSON") from exc
    rows = data.get("rows") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise RecordingError('JSON must be a list of rows or {"rows": [...]}')
    return _build(rows)


def load(path: str, fmt: str | None = None) -> Recording:
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    fmt = fmt or ("json" if path.lower().endswith(".json") else "csv")
    return load_json(text) if fmt == "json" else load_csv(text)


def _window_starts(first: int, last: int, align: str) -> list[int]:
    step = ingestion.WINDOW_SECONDS
    start = first - (first % step) if align == ALIGN_CLOCK else first
    starts = []
    while start <= last:
        starts.append(start)
        start += step
    return starts


def _round(value: float | None, places: int = 2) -> float | None:
    return None if value is None else round(value, places)


def replay(recording: Recording, *, align: str = ALIGN_CLOCK, per_window: bool = False) -> dict:
    """Run every window of ``recording`` through the server's window rule."""
    step = ingestion.WINDOW_SECONDS
    first, last = min(recording.seconds), max(recording.seconds)
    full: list[int] = []
    edge = 0
    for start in _window_starts(first, last, align):
        if start >= first and start + step - 1 <= last:
            full.append(start)
        else:
            edge += 1

    usable_counts: dict[str, list[int]] = {v: [] for v in VITALS}
    implausible: dict[str, int] = dict.fromkeys(VITALS, 0)
    median_diffs: dict[str, list[float]] = {v: [] for v in VITALS}
    mean_diffs: dict[str, list[float]] = {v: [] for v in VITALS}
    reference_windows: dict[str, int] = dict.fromkeys(VITALS, 0)
    quality: dict[str, int] = {}
    windows_out = []

    for start in full:
        seconds = [recording.seconds.get(start + i) for i in range(step)]
        samples = {name: [row.get(name) if row else None for row in seconds] for name in VITALS}
        parsed = ingestion.ParsedWindow(window_start=datetime.fromtimestamp(start, tz=UTC), samples=samples, bp=[])
        summary = ingestion.summarise_window(parsed)
        quality[summary["window_quality"]] = quality.get(summary["window_quality"], 0) + 1
        window_row: dict = {
            "window_start": parsed.window_start.isoformat(),
            "quality": summary["window_quality"],
            "vitals": {},
        }
        for name in VITALS:
            low, high = ingestion.STREAM_LIMITS[name]
            median, counts = ingestion.window_value(samples[name], low, high)
            usable_counts[name].append(counts["usable"])
            implausible[name] += counts["implausible"]
            entry: dict = {"usable": counts["usable"], "median": _round(median)}
            if recording.has_reference.get(name):
                ref_samples = [row.get(REFERENCE_PREFIX + name) if row else None for row in seconds]
                ref_median, _ = ingestion.window_value(ref_samples, low, high)
                entry["reference_median"] = _round(ref_median)
                if median is not None and ref_median is not None:
                    reference_windows[name] += 1
                    usable = [float(v) for v in samples[name] if v is not None and low <= v <= high]
                    median_diffs[name].append(median - ref_median)
                    mean_diffs[name].append(statistics.fmean(usable) - ref_median)
            window_row["vitals"][name] = entry
        if per_window:
            windows_out.append(window_row)

    vitals_out = {}
    for name in VITALS:
        per_window_usable = usable_counts[name]
        passing = sum(1 for c in per_window_usable if c >= ingestion.MIN_USABLE_SAMPLES)
        out: dict = {
            "unit": UNITS[name],
            "windows": len(per_window_usable),
            "passing": passing,
            "coverage_pct": _round(100.0 * passing / len(per_window_usable), 1) if per_window_usable else None,
            "usable_seconds": {
                "min": min(per_window_usable) if per_window_usable else None,
                "p10": percentile([float(c) for c in per_window_usable], 0.10),
                "median": statistics.median(per_window_usable) if per_window_usable else None,
                "max": max(per_window_usable) if per_window_usable else None,
            },
            "implausible_samples": implausible[name],
            "threshold_sweep": {str(t): sum(1 for c in per_window_usable if c >= t) for t in THRESHOLDS},
        }
        if recording.has_reference.get(name):
            out["reference"] = {
                "windows_compared": reference_windows[name],
                "window_median_minus_reference": agreement(median_diffs[name]),
                "window_mean_minus_reference": agreement(mean_diffs[name]),
            }
        vitals_out[name] = out

    result: dict = {
        "rule": {
            "window_seconds": step,
            "min_usable_seconds": ingestion.MIN_USABLE_SAMPLES,
            "statistic": "median",
            "plausibility_limits": {name: list(ingestion.STREAM_LIMITS[name]) for name in VITALS},
        },
        "recording": {
            "rows": recording.rows,
            "first": datetime.fromtimestamp(first, tz=UTC).isoformat(),
            "last": datetime.fromtimestamp(last, tz=UTC).isoformat(),
            "seconds_spanned": last - first + 1,
            "seconds_with_a_row": len(recording.seconds),
            "duplicate_seconds": recording.duplicate_seconds,
            "unparseable_values": recording.unparseable_values,
            "ignored_columns": recording.ignored_columns,
            "reference_columns": sorted(REFERENCE_PREFIX + v for v, ok in recording.has_reference.items() if ok),
        },
        "alignment": align,
        "windows": {"full": len(full), "edge_excluded": edge},
        "window_quality": quality,
        "vitals": vitals_out,
    }
    if per_window:
        result["per_window"] = windows_out
    return result


def synthetic_rows(
    start: datetime,
    seconds: int,
    *,
    heart_rate=lambda i: 84.0,
    dropout=lambda i: False,
    reference=True,
) -> list[dict]:
    """A synthetic per-second recording, for tests and for checking the tool
    end to end before real data exists. Never a stand-in for a band."""
    rows = []
    for i in range(seconds):
        lost = dropout(i)
        hr = heart_rate(i)
        row = {
            "timestamp": (start + timedelta(seconds=i)).isoformat(),
            "heart_rate": None if lost else hr,
            "spo2": None if lost else 98.0,
            "temperature": None if lost else 36.8,
            "respiratory_rate": None if lost else 16.0,
        }
        if reference:
            row["ref_heart_rate"] = 84.0
        rows.append(row)
    return rows
