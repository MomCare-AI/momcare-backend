"""How often would the safety net flag a set of readings? (Phase 3, roadmap item 11)

The September rules engine was rejected for flagging about 85% of readings, so
the net's Low/Medium/High shares are measured on real data before it goes live.
Framework-free like the rest of ``momcare_model``; the management command
``safety_net_flag_rate`` is a thin wrapper.

Two CSV layouts are understood:

- MomCare's own training/test files (``momcare_model/data/*.csv``, not in the
  repository): columns named as ``config.FEATURE_COLS`` (glucose in mg/dL,
  temperature in °F) and ``risk_level``.
- The public UCI "Maternal Health Risk" dataset (id 863; Ahmed & Kashem 2020):
  ``Age, SystolicBP, DiastolicBP, BS, BodyTemp, HeartRate, RiskLevel``, with
  blood sugar ``BS`` in mmol/L (converted here, x 18.016) and temperature in °F.

Nothing in either file says when a glucose sample was taken, so it is scored
with the random bands (``glucose_context`` "unknown") unless told otherwise.
"""

from __future__ import annotations

import csv
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from momcare_model import safety_net

MMOL_TO_MG_DL = 18.016

UCI_COLUMNS = {
    "SystolicBP": "systolic_bp",
    "DiastolicBP": "diastolic_bp",
    "BS": "blood_glucose",
    "BodyTemp": "body_temp_f",
    "HeartRate": "heart_rate",
}
NET_FIELDS = ("systolic_bp", "diastolic_bp", "heart_rate", "body_temp_f", "hemoglobin", "blood_glucose")


def _number(raw: Any) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text.lower() in ("nan", "na", "none"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def read_rows(path: Path) -> tuple[str, list[dict[str, Any]]]:
    """``(layout, rows)``: each row as net input values plus ``label``."""
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        columns = set(reader.fieldnames or [])
        layout = "uci" if {"SystolicBP", "BS"} <= columns else "momcare"
        rows: list[dict[str, Any]] = []
        for raw in reader:
            row: dict[str, Any] = {}
            if layout == "uci":
                for source, target in UCI_COLUMNS.items():
                    row[target] = _number(raw.get(source))
                if row["blood_glucose"] is not None:
                    row["blood_glucose"] = round(row["blood_glucose"] * MMOL_TO_MG_DL, 1)
                row["label"] = (raw.get("RiskLevel") or "").replace(" risk", "").strip().lower()
            else:
                for field in NET_FIELDS:
                    row[field] = _number(raw.get(field))
                row["label"] = str(raw.get("risk_level", "")).strip().lower()
            rows.append(row)
    return layout, rows


def flag_rate(
    rows: Iterable[dict[str, Any]],
    *,
    glucose_context: str = "unknown",
    gestational_weeks: int | None = None,
) -> dict[str, Any]:
    """Shares of Low / Medium / High (and not-assessable), which metrics drove
    the non-Low rows, and a crosstab against the file's own label."""
    levels: Counter[str] = Counter()
    drivers: Counter[str] = Counter()
    crosstab: dict[str, Counter[str]] = {}
    total = 0
    for row in rows:
        total += 1
        values = {field: row.get(field) for field in NET_FIELDS}
        values["glucose_context"] = glucose_context
        result = safety_net.evaluate(values, gestational_weeks=gestational_weeks)
        level = result["level"] or "not_assessed"
        levels[level] += 1
        for reason in result["reasons"]:
            drivers[f"{reason['metric']}:{reason['band']}"] += 1
        if row.get("label"):
            crosstab.setdefault(row["label"], Counter())[level] += 1

    def share(count: int) -> float:
        return round(100.0 * count / total, 1) if total else 0.0

    order = ("low", "medium", "high", "not_assessed")
    return {
        "rows": total,
        "counts": {level: levels.get(level, 0) for level in order},
        "percent": {level: share(levels.get(level, 0)) for level in order},
        "flagged_percent": share(levels.get("medium", 0) + levels.get("high", 0)),
        "drivers": dict(drivers.most_common()),
        "by_label": {label: {level: counts.get(level, 0) for level in order} for label, counts in crosstab.items()},
    }
