"""predict(vitals) -> dict | None — the single inference entry point.

The only function anything outside this package should ever call. The
artifact is loaded once per process and cached at module level — with two
gunicorn workers on a memory-constrained instance, re-reading the model files
from disk on every single reading would be pure waste.

Returns ``None`` when none of the measured vitals (``MEASURED_VITALS``: blood
pressure, temperature, heart rate, hemoglobin, glucose) is present. With none
of them, the imputer would fill those inputs from training medians and the
model would still confidently return a risk level — a fabricated guess
wearing a real confidence score, built from no actual reading. Age is not
enough: it comes from her date of birth, so it is always present, and on its
own the model answered "low" at 0.82 for a 27-year-old and "high" for a
40-year-old (found 21 Dec 2026, on readings that carried only SpO2). Nor are
the band's stress and activity scores, which are not vitals. Callers must
treat ``None`` as "not enough data to assess," never as an error to work
around.

``out_of_range`` names every input outside the range the model was trained
on (``training_ranges()``, stored in the artifact's metadata). Outside it the
trees answer from their last split, with confidence as high as anywhere else:
a hemoglobin of 25 g/dL came back "low" at 1.000. The caller sends such an
assessment for review; this function never changes the answer itself.

Deliberately does NOT apply the Africa+Medium->High rule or the confidence
threshold — those are postprocessing decisions for
modules.pregnancy.vitals.services.reassess_risk() (moved out of
core.monitoring on 2026-09-16, same function), which has the pregnancy's
region and hospital available and this function does not. This reports only
what the model itself produced.

No pandas here, on purpose — pandas is a training-only dependency (see the
``ml-train`` group in pyproject.toml), never installed in production. Missing
vitals are represented as ``float("nan")``, not ``None``, because that is
what the fitted SimpleImputer was configured to treat as missing.

``joblib.load`` deserializes via pickle, which is unsafe for untrusted input
— but the file it reads here (``imputer.joblib``) is produced by our own
train.py and shipped as part of this repo's own artifact, never accepted
from a request or an external source.
"""

from __future__ import annotations

import json
import math

import joblib
from sklearn.impute import SimpleImputer
from xgboost import XGBClassifier

from momcare_model import clinical_categories
from momcare_model.config import FEATURE_COLS, LABEL_BY_CODE, artifact_dir

# The inputs that are a measurement of her body. At least one must be present
# for the model to answer (see the module docstring).
MEASURED_VITALS = ("systolic_bp", "diastolic_bp", "body_temp_f", "heart_rate", "hemoglobin", "blood_glucose")

_model: XGBClassifier | None = None
_imputer: SimpleImputer | None = None
_ranges: dict[str, tuple[float, float]] | None = None


def _clean(value) -> float:
    return float(value) if value is not None else math.nan


def _load() -> tuple[XGBClassifier, SimpleImputer]:
    global _model, _imputer
    if _model is None or _imputer is None:
        artifact = artifact_dir()
        model = XGBClassifier()
        model.load_model(str(artifact / "xgboost_model.json"))
        _model = model
        _imputer = joblib.load(artifact / "imputer.joblib")
    return _model, _imputer


def training_ranges() -> dict[str, tuple[float, float]]:
    """``{feature: (min, max)}`` the active model was trained on, from its
    ``metadata.json``. Empty for an artifact that does not record them."""
    global _ranges
    if _ranges is None:
        metadata = json.loads((artifact_dir() / "metadata.json").read_text())
        _ranges = {k: (float(v[0]), float(v[1])) for k, v in metadata.get("training_ranges", {}).items()}
    return _ranges


def out_of_training_range(vitals: dict) -> list[str]:
    """The provided features outside the active model's training range."""
    ranges = training_ranges()
    out = []
    for col in FEATURE_COLS:
        value, bounds = vitals.get(col), ranges.get(col)
        if value is None or bounds is None:
            continue
        if not bounds[0] <= float(value) <= bounds[1]:
            out.append(col)
    return out


def predict(vitals: dict) -> dict | None:
    """``vitals``: any subset of FEATURE_COLS; missing entries as None or absent.

    Returns None if none of ``MEASURED_VITALS`` was actually provided — see
    module docstring.
    """
    if all(vitals.get(col) is None for col in MEASURED_VITALS):
        return None

    model, imputer = _load()

    row = [[_clean(vitals.get(col)) for col in FEATURE_COLS]]
    row_imputed = imputer.transform(row)

    probabilities = model.predict_proba(row_imputed)[0]
    code = int(probabilities.argmax())
    confidence = float(probabilities[code])

    return {
        "risk_level": LABEL_BY_CODE[code],
        "confidence": confidence,
        "out_of_range": out_of_training_range(vitals),
        **clinical_categories.categorize(vitals),
    }
