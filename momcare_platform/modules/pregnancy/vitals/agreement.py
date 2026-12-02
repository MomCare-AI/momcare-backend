"""Plain agreement statistics between a device and a reference (Phase 15).

Framework-free (no Django): used by the cuff-calibration report
(``calibration.py``) and the window-rule replay (``window_replay.py``), and
tested as pure functions.

Differences are always **device minus reference** (Bland and Altman's
convention: a positive bias means the band reads high). The statistics are the
ones a validation report quotes:

- ``bias``: the mean difference;
- ``sd``: the sample standard deviation of the differences (n - 1);
- ``loa_lower`` / ``loa_upper``: Bland-Altman 95% limits of agreement,
  bias +/- 1.96 SD (Bland JM, Altman DG. Statistical methods for assessing
  agreement between two methods of clinical measurement. Lancet
  1986;327(8476):307-310);
- ``mean_abs_diff``: the mean absolute difference (what IEEE 1708 grades
  cuffless monitors on; reported, not judged here);
- ``within``: the share of differences within 5, 10 and 15 units (the
  bands the British Hypertension Society protocol counts; reported, no grade).

Nothing here decides a pass: that is ``calibration.iso_81060_2_criterion_1``,
which also enforces the minimum sample.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable

LOA_Z = 1.96
WITHIN_LIMITS = (5, 10, 15)


def _round(value: float | None, places: int = 2) -> float | None:
    return None if value is None else round(value, places)


def agreement(differences: Iterable[float]) -> dict:
    """Agreement statistics for ``differences`` (device minus reference).

    With no difference every statistic is None; with one, the SD and the
    limits are None (a spread needs two values) -- never a zero that would
    read as perfect agreement.
    """
    diffs = [float(d) for d in differences if d is not None and math.isfinite(float(d))]
    n = len(diffs)
    out: dict = {
        "n": n,
        "bias": None,
        "sd": None,
        "loa_lower": None,
        "loa_upper": None,
        "mean_abs_diff": None,
        "within": {str(limit): None for limit in WITHIN_LIMITS},
    }
    if n == 0:
        return out
    bias = statistics.fmean(diffs)
    out["bias"] = _round(bias)
    out["mean_abs_diff"] = _round(statistics.fmean(abs(d) for d in diffs))
    out["within"] = {
        str(limit): _round(100.0 * sum(1 for d in diffs if abs(d) <= limit) / n, 1) for limit in WITHIN_LIMITS
    }
    if n >= 2:
        sd = statistics.stdev(diffs)
        out["sd"] = _round(sd)
        out["loa_lower"] = _round(bias - LOA_Z * sd)
        out["loa_upper"] = _round(bias + LOA_Z * sd)
    return out


def percentile(values: list[float], fraction: float) -> float | None:
    """Nearest-rank percentile (no interpolation): a value that actually
    occurred, which is what a count of usable seconds should report."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[rank - 1]
