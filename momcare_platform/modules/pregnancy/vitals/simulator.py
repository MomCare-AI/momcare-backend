"""A simulated health band: five-minute windows of per-second vitals (Phase 5).

Framework-free on purpose (no Django import), so ``scripts/band_simulator.py``
can stream the same windows over HTTP that ``manage.py simulate_band`` feeds
straight into the ingestion service.

The numbers are plausible test data, not clinical reference values: they are
picked so each scenario exercises one path of the pipeline (the window rule,
the safety net, idempotency, out-of-order scoring), not to model physiology.

Stress and activity are emitted directly on the model's 0-10 scales (see the
Phase 5 design doc for how Phase 15 maps a real band's measures onto them).
Temperature is emitted in degrees Celsius, as a band sensor reports it.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

WINDOW_SECONDS = 300
SCENARIOS = ("normal", "gradual_hypertension", "sensor_dropout", "offline_buffering", "out_of_order")
BATCH = 12


def window_starts(count: int, *, end: datetime | None = None) -> list[datetime]:
    """``count`` consecutive window starts ending at the last whole five
    minutes before ``end`` (default: now), oldest first."""
    end = end or datetime.now(UTC)
    last_end = end.replace(second=0, microsecond=0) - timedelta(minutes=end.minute % 5)
    first = last_end - timedelta(seconds=WINDOW_SECONDS * count)
    return [first + timedelta(seconds=WINDOW_SECONDS * i) for i in range(count)]


def _stream(rng: random.Random, base: float, spread: float, *, digits: int = 0) -> list[float | None]:
    values: list[float | None] = []
    for _ in range(WINDOW_SECONDS):
        value = rng.gauss(base, spread)
        values.append(round(value, digits) if digits else round(value))
    return values


def _with_artefacts(rng: random.Random, values: list, *, spike: float, count: int = 10) -> list:
    """A short burst of motion artefact: what the median is there to ignore."""
    start = rng.randrange(0, WINDOW_SECONDS - count)
    for i in range(start, start + count):
        values[i] = spike
    return values


def make_window(
    start: datetime,
    *,
    rng: random.Random,
    heart_rate: float = 82,
    spo2: float = 98,
    temperature_c: float = 36.8,
    respiratory_rate: float = 16,
    bp: tuple[float, float] | None = None,
    stress: float = 3,
    activity: float = 5,
    dropout: float = 0.0,
) -> dict:
    """One window payload. ``dropout`` is the share of seconds with no sample."""
    samples = {
        "heart_rate": _with_artefacts(rng, _stream(rng, heart_rate, 2.5), spike=heart_rate + 45),
        "spo2": _stream(rng, spo2, 0.6),
        "temperature": _stream(rng, temperature_c, 0.05, digits=2),
        "respiratory_rate": _stream(rng, respiratory_rate, 1.0),
    }
    if dropout:
        for name, values in samples.items():
            samples[name] = [None if rng.random() < dropout else v for v in values]
    window: dict = {
        "window_start": start.isoformat(),
        "samples": samples,
        "bp": [],
        "stress_score": round(stress, 1),
        "activity_score": round(activity, 1),
        "steps": rng.randrange(0, 400),
        "sleep_minutes": 0,
    }
    if bp is not None:
        measured = start + timedelta(seconds=rng.randrange(30, WINDOW_SECONDS - 30))
        window["bp"] = [{"systolic": round(bp[0]), "diastolic": round(bp[1]), "measured_at": measured.isoformat()}]
    return window


def generate(scenario: str, count: int, *, end: datetime | None = None, seed: int = 7) -> list[dict]:
    """The windows of a scenario, oldest first."""
    if scenario not in SCENARIOS:
        raise ValueError(f"scenario must be one of {SCENARIOS}")
    rng = random.Random(seed)  # noqa: S311 -- test data, not security
    starts = window_starts(count, end=end)
    windows = []
    for i, start in enumerate(starts):
        progress = i / max(count - 1, 1)
        bp: tuple[float, float] | None
        if scenario == "gradual_hypertension":
            # 118/76 climbing to 172/114 by the last window, measured every window.
            bp = (118 + 54 * progress, 76 + 38 * progress)
            windows.append(make_window(start, rng=rng, heart_rate=82 + 18 * progress, bp=bp, stress=3 + 4 * progress))
        elif scenario == "sensor_dropout":
            # Every third window loses most seconds (too few for a median);
            # every fifth loses everything; the rest are fine.
            dropout = 1.0 if i % 5 == 4 else (0.7 if i % 3 == 2 else 0.05)
            bp = (116, 74) if i % 6 == 0 and dropout < 1 else None
            window = make_window(start, rng=rng, bp=bp, dropout=dropout)
            if dropout == 1.0:
                window.update({"stress_score": None, "activity_score": None, "steps": None, "bp": []})
            windows.append(window)
        else:
            bp = (118 + rng.uniform(-4, 4), 76 + rng.uniform(-3, 3)) if i % 6 == 0 else None
            windows.append(make_window(start, rng=rng, bp=bp))
    return windows


def upload_plan(scenario: str, windows: list[dict], *, seed: int = 7) -> list[list[dict]]:
    """The batches in the order her phone would send them.

    - normal / gradual_hypertension / sensor_dropout: live, one window a request.
    - offline_buffering: the first third live, then the phone loses its
      connection and later sends the buffer 12 at a time -- and, as a flaky
      network does, sends the last batch twice (the server must not store it twice).
    - out_of_order: batches of 12, newest batch first and shuffled inside.
    """
    rng = random.Random(seed)  # noqa: S311
    if scenario == "offline_buffering":
        live = len(windows) // 3
        batches = [[w] for w in windows[:live]]
        buffered = windows[live:]
        batches += [buffered[i : i + BATCH] for i in range(0, len(buffered), BATCH)]
        if len(batches) > live:
            batches.append(list(batches[-1]))
        return batches
    if scenario == "out_of_order":
        batches = [windows[i : i + BATCH] for i in range(0, len(windows), BATCH)]
        batches.reverse()
        for batch in batches:
            rng.shuffle(batch)
        return batches
    return [[w] for w in windows]
