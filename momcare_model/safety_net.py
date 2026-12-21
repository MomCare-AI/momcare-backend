"""The guideline safety net -- pure, framework-free, beside ``predict()``.

The model answers "does this combination of vitals look like the risky
pregnancies I was trained on?". It can be confidently wrong about a single
value far outside anything in its training data: a systolic of 190 on an
otherwise ordinary row is one feature among nine. The safety net answers a
narrower question the guidelines already answer -- "is any one vital past a
published line?" -- and the final risk is the higher of the two (Phase 3,
decision D3; fusion lives in ``modules.pregnancy.vitals.services``).

Three levels per metric, on **both sides** wherever a source defines that side:

- Low    = inside the effective normal range (platform, or a hospital/branch/
           patient override from ``DataBound``);
- Medium = outside the normal range but inside the guideline's severe lines;
- High   = past a severe line. Severe lines come ONLY from the platform table
           below (proposal P5) -- a custom bound moves the normal range, never
           the severe lines, and must sit inside them.

Overall: one High, or Medium on two or more parameters, is High (the MEOWS
"1 red or 2 yellow" rule, Friedman 2018 / Singh 2012); one Medium is Medium;
otherwise Low. ``None`` when nothing could be checked -- a reading with no
checkable value is "not assessed", never "Low".

Nothing here imports Django or the platform (import-linter contract
"momcare_model stays framework-free"): the caller passes the values, the
gestational age and the effective bounds, and gets plain data back.

Every number in ``PLATFORM_RULES`` is cited to a named source in ``SOURCES``.
The verification state of each citation is carried with it, unchanged from the
Phase 3 source check: several were confirmed only through search extracts or
secondary summaries, and **none of these thresholds has been reviewed by an
obstetrician**. See docs/design/2026-12-01-phase-3-safety-net-design.md.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

LOW = "low"
MEDIUM = "medium"
HIGH = "high"
SEVERITY = {LOW: 0, MEDIUM: 1, HIGH: 2}

COMPLETE = "complete"
PARTIAL = "partial"
NONE = "none"

# ── Sources ──────────────────────────────────────────────────────────────────
# ``status`` is the honest state of the check made on 1 Dec 2026:
#   V-search     -- the value appeared in an extract quoting the named document;
#   V-secondary  -- confirmed only through a secondary summary;
#   UNVERIFIED   -- standard knowledge, not seen in any extract.
# Nobody has opened every PDF yet; that is listed as a step before clinical use.


@dataclass(frozen=True)
class Source:
    key: str
    citation: str
    detail: str
    status: str


SOURCES: dict[str, Source] = {
    s.key: s
    for s in (
        Source(
            "MEOWS",
            "Friedman AM et al. Implementing obstetric early warning systems. AJP Rep 2018;8(2):e79-e84. "
            "doi:10.1055/s-0038-1641569",
            "Table 1 (MEOWS, after Singh 2012 / CEMACH)",
            "V-search",
        ),
        Source(
            "MERC",
            "Mhyre JM et al. The maternal early warning criteria. Obstet Gynecol 2014;124(4):782-786. "
            "doi:10.1097/AOG.0000000000000480",
            "Values as reproduced in Friedman 2018 Table 2",
            "V-search",
        ),
        Source(
            "SINGH",
            "Singh S et al. A validation study of the CEMACH recommended MEOWS. Anaesthesia 2012;67(1):12-18. "
            "doi:10.1111/j.1365-2044.2011.06896.x",
            "Trigger rule: 1 red or 2 yellow (abstract only)",
            "V-search",
        ),
        Source(
            "ACOG222",
            "ACOG Practice Bulletin No. 222, Gestational Hypertension and Preeclampsia. "
            "Obstet Gynecol 2020;135(6):e237-e260",
            "Hypertension >=140/90; severe >=160/110",
            "V-search",
        ),
        Source(
            "WHO-HB24",
            "WHO. Guideline on haemoglobin cutoffs to define anaemia in individuals and populations. "
            "Geneva, 2024. ISBN 978-92-4-008854-2",
            "Table 3, pregnancy rows by trimester (T2 V-search, T1 V-search, T3 = T1 V-secondary)",
            "V-search",
        ),
        Source(
            "WHO-GDM13",
            "WHO. Diagnostic criteria and classification of hyperglycaemia first detected in pregnancy. "
            "WHO/NMH/MND/13.2, 2013",
            "Fasting 5.1-6.9 mmol/L (92-125 mg/dL) GDM; >=7.0 mmol/L (126 mg/dL) diabetes in pregnancy",
            "V-search",
        ),
        Source(
            "WHO-DIP-200",
            "WHO 2006/2013 diabetes-in-pregnancy criteria: 2-h or random plasma glucose >=11.1 mmol/L (200 mg/dL)",
            "Random >=200 mg/dL (with symptoms) -- not seen in an extract this session",
            "UNVERIFIED",
        ),
        Source(
            "ADA6",
            "ADA. 6. Glycemic Goals, Hypoglycemia and Hyperglycemic Crises: Standards of Care in Diabetes-2026. "
            "Diabetes Care 2026;49(Suppl 1). doi:10.2337/dc26-S006",
            "Hypoglycaemia level 1 <70 mg/dL, level 2 <54 mg/dL (2025 Table 6.4; 2026 wording unverified)",
            "V-secondary",
        ),
        Source(
            "ADA15",
            "ADA. 15. Management of Diabetes in Pregnancy: Standards of Care in Diabetes-2026. "
            "Diabetes Care 2026;49(Suppl 1):S321-S338. doi:10.2337/dc26-S015",
            "Pregnancy targets: fasting <95, 1-h post-meal <140, 2-h post-meal <120 mg/dL (treatment targets)",
            "V-secondary",
        ),
        Source(
            "MEWS-UK24",
            "Gerry S, Bedford J, Redfern OC, et al. Development of a national maternity early warning score: "
            "centile based score development and Delphi informed escalation pathways. BMJ Med 2024;3(1):e000748. "
            "doi:10.1136/bmjmed-2023-000748",
            "Table 2 (antenatal): diastolic <=56 mmHg scores 2 points, 57-61 scores 1; temperature >=37.6 degC "
            "scores 2 (full text read through PMC11097818, 21 Dec 2026)",
            "V-search",
        ),
        Source(
            "WHO-PV16",
            "Arber DA et al. The 2016 revision to the World Health Organization classification of myeloid neoplasms "
            "and acute leukemia. Blood 2016;127(20):2391-2405. doi:10.1182/blood-2016-03-643544",
            "Polycythaemia vera major criterion: hemoglobin >16.0 g/dL in women (as quoted in PMC5915302, Table 1)",
            "V-secondary",
        ),
        Source(
            "INTERBIO23",
            "Ohuma EO et al. Association between maternal haemoglobin concentrations and maternal and neonatal "
            "outcomes: the INTERBIO-21st fetal study. Lancet Haematol 2023;10(9):e756-e766. "
            "doi:10.1016/S2352-3026(23)00170-9",
            "Abstract: against 110 g/L, preterm birth risk more than doubled at 165 g/L and pregnancy-induced "
            "hypertension at 170 g/L; the authors ask for a high-Hb threshold in pregnancy (PubMed 37482061)",
            "V-search",
        ),
        Source(
            "BUILDER",
            "MomCare builder's call (Phase 3 design doc)",
            "A choice made where no source draws the line; recorded for obstetrician review",
            "builder's call",
        ),
    )
}


# ── The platform table ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class MetricRule:
    """One metric's platform bands.

    ``normal_min``/``normal_max`` are inclusive; ``None`` means that side is
    not checked because no source draws a line there (never a silent 0).
    ``severe_low``: value **below** it is High. ``severe_high``: value at or
    above it (``severe_high_inclusive``) or strictly above it is High -- the
    operator follows the source's own wording (">=160" vs ">120").

    ``group`` is the parameter the "two Mediums" rule counts: systolic and
    diastolic are one blood-pressure parameter (builder's call -- ACOG grades
    hypertension by either number, so 145/95 is one finding, not two).
    """

    metric: str
    label: str
    plain_label: str
    unit: str
    group: str
    normal_min: float | None
    normal_max: float | None
    severe_low: float | None
    severe_high: float | None
    severe_high_inclusive: bool = True
    sources: dict[str, tuple[str, ...]] = field(default_factory=dict)
    notes: str = ""

    def as_bounds(self) -> tuple[float | None, float | None]:
        return self.normal_min, self.normal_max


def _rule(**kwargs: Any) -> MetricRule:
    return MetricRule(**kwargs)


# Hemoglobin's normal minimum depends on the trimester (WHO 2024 Table 3); the
# T1/T3 value is the base rule and ``platform_rule("hemoglobin", weeks)`` swaps
# in the T2 one. The high side (21 Dec 2026) is the same in every trimester:
# above 16.0 g/dL is WHO's line for too many red cells in women (WHO-PV16), and
# a pregnancy cohort found preterm-birth risk doubled from 16.5 (INTERBIO23).
# No source gives a severe high line, so a high value is Medium, never High.
HB_T1_T3_NORMAL_MIN = 11.0
HB_T2_NORMAL_MIN = 10.5
HB_HIGH_NORMAL_MAX = 16.0
HB_SEVERE = 7.0
# Diastolic low side (21 Dec 2026): England's 2024 national maternity early
# warning score gives 2 points (its red zone) at <=56 mmHg. Used here as
# Medium, not High (the user's choice): the red line alone flags about one
# reading in ten in our training data, and no other source draws one.
DIASTOLIC_LOW_NORMAL_MIN = 57
T2_FIRST_WEEK = 14  # 14+0
T3_FIRST_WEEK = 28  # 28+0

_GLUCOSE_LOW_SOURCES = ("ADA6",)

PLATFORM_RULES: dict[str, MetricRule] = {
    r.metric: r
    for r in (
        _rule(
            metric="systolic_bp",
            label="Systolic blood pressure",
            plain_label="blood pressure",
            unit="mmHg",
            group="blood_pressure",
            normal_min=100,
            normal_max=139,
            severe_low=90,
            severe_high=160,
            sources={
                "severe_low": ("MEOWS", "MERC"),
                "medium_low": ("MEOWS",),
                "medium_high": ("ACOG222",),
                "severe_high": ("ACOG222", "MEOWS", "MERC"),
            },
            notes="Medium on the high side starts at 140 (ACOG/WHO), not MEOWS's 150.",
        ),
        _rule(
            metric="diastolic_bp",
            label="Diastolic blood pressure",
            plain_label="blood pressure",
            unit="mmHg",
            group="blood_pressure",
            normal_min=DIASTOLIC_LOW_NORMAL_MIN,
            normal_max=89,
            severe_low=None,
            severe_high=110,
            sources={"medium_low": ("MEWS-UK24", "BUILDER"), "medium_high": ("ACOG222",), "severe_high": ("ACOG222",)},
            notes=(
                "Severe line >=110 follows ACOG PB 222. MEOWS and MERC call >100 red -- disagreement recorded for "
                "obstetrician review. Low side: <=56 is Medium, from the national MEWS 2024 red line (2 points), "
                "softened to Medium by choice; its 57-61 one-point band is not used. No High on the low side."
            ),
        ),
        _rule(
            metric="heart_rate",
            label="Heart rate",
            plain_label="heart rate",
            unit="/min",
            group="heart_rate",
            normal_min=50,
            normal_max=100,
            severe_low=40,
            severe_high=120,
            severe_high_inclusive=False,
            sources={
                "severe_low": ("MEOWS",),
                "medium_low": ("MEOWS",),
                "medium_high": ("MEOWS",),
                "severe_high": ("MEOWS", "MERC"),
            },
            notes="100 stays Normal (tachycardia is >100); MEOWS's overlapping '100-120' read that way.",
        ),
        _rule(
            metric="respiratory_rate",
            label="Respiratory rate",
            plain_label="breathing rate",
            unit="/min",
            group="respiratory_rate",
            normal_min=10,
            normal_max=20,
            severe_low=10,
            severe_high=30,
            severe_high_inclusive=False,
            sources={"severe_low": ("MEOWS", "MERC"), "medium_high": ("MEOWS",), "severe_high": ("MEOWS", "MERC")},
            notes="No published Medium on the low side: below 10 is High at once.",
        ),
        _rule(
            metric="body_temp_c",
            label="Body temperature",
            plain_label="temperature",
            unit="°C",
            group="temperature",
            normal_min=36.0,
            normal_max=37.99,
            severe_low=35.0,
            severe_high=38.0,
            severe_high_inclusive=True,
            sources={"severe_low": ("MEOWS",), "medium_low": ("MEOWS",), "severe_high": ("MEOWS", "MEWS-UK24")},
            notes=(
                "Readings are stored in °F and converted here. No published Medium on the high side: 38.0 and above "
                "is High. MEOWS writes '>38'; 38.0 itself (100.4 °F, the fever line the label uses) counts as High "
                "because the national MEWS 2024 already scores >=37.6 as 2 points."
            ),
        ),
        _rule(
            metric="spo2",
            label="Oxygen saturation (SpO2)",
            plain_label="oxygen level",
            unit="%",
            group="spo2",
            normal_min=95,
            normal_max=None,
            severe_low=95,
            severe_high=None,
            sources={"severe_low": ("MEOWS", "MERC")},
            notes="Below 95% is High (room air, sea level). No published Medium.",
        ),
        _rule(
            metric="hemoglobin",
            label="Hemoglobin",
            plain_label="hemoglobin (blood count)",
            unit="g/dL",
            group="hemoglobin",
            normal_min=HB_T1_T3_NORMAL_MIN,
            normal_max=HB_HIGH_NORMAL_MAX,
            severe_low=HB_SEVERE,
            severe_high=None,
            sources={
                "severe_low": ("WHO-HB24",),
                "medium_low": ("WHO-HB24",),
                "medium_high": ("WHO-PV16", "INTERBIO23"),
            },
            notes=(
                "Normal >=11.0 g/dL in trimesters 1 and 3, >=10.5 in trimester 2 (weeks 14+0 to 27+6). Unknown "
                "gestational age uses 11.0, the more sensitive line. No altitude or smoking adjustment. Above 16.0 "
                "is Medium in every trimester (WHO's line for women; no source gives a severe high line)."
            ),
        ),
        _rule(
            metric="glucose_fasting",
            label="Blood glucose (fasting)",
            plain_label="blood sugar",
            unit="mg/dL",
            group="glucose",
            normal_min=70,
            normal_max=91,
            severe_low=54,
            severe_high=126,
            sources={
                "severe_low": _GLUCOSE_LOW_SOURCES,
                "medium_low": _GLUCOSE_LOW_SOURCES,
                "medium_high": ("WHO-GDM13",),
                "severe_high": ("WHO-GDM13",),
            },
        ),
        _rule(
            metric="glucose_post_meal_1h",
            label="Blood glucose (1 h after a meal)",
            plain_label="blood sugar",
            unit="mg/dL",
            group="glucose",
            normal_min=70,
            normal_max=139,
            severe_low=54,
            severe_high=200,
            sources={
                "severe_low": _GLUCOSE_LOW_SOURCES,
                "medium_low": _GLUCOSE_LOW_SOURCES,
                "medium_high": ("ADA15", "BUILDER"),
                "severe_high": ("WHO-DIP-200", "BUILDER"),
            },
            notes="Medium = above ADA's 1-h pregnancy target (a treatment target, used here as 'above target').",
        ),
        _rule(
            metric="glucose_post_meal_2h",
            label="Blood glucose (2 h after a meal)",
            plain_label="blood sugar",
            unit="mg/dL",
            group="glucose",
            normal_min=70,
            normal_max=119,
            severe_low=54,
            severe_high=200,
            sources={
                "severe_low": _GLUCOSE_LOW_SOURCES,
                "medium_low": _GLUCOSE_LOW_SOURCES,
                "medium_high": ("ADA15", "BUILDER"),
                "severe_high": ("WHO-DIP-200", "BUILDER"),
            },
            notes="Medium = above ADA's 2-h pregnancy target (a treatment target, used here as 'above target').",
        ),
        _rule(
            metric="glucose_random",
            label="Blood glucose (random or timing unknown)",
            plain_label="blood sugar",
            unit="mg/dL",
            group="glucose",
            normal_min=70,
            normal_max=139,
            severe_low=54,
            severe_high=200,
            sources={
                "severe_low": _GLUCOSE_LOW_SOURCES,
                "medium_low": _GLUCOSE_LOW_SOURCES,
                "medium_high": ("ADA15", "BUILDER"),
                "severe_high": ("WHO-DIP-200", "BUILDER"),
            },
            notes=(
                "Used for 'random' and for 'unknown' timing. The fasting bands are never applied to a reading not "
                "known to be fasting: they would over-flag ordinary post-meal values."
            ),
        ),
    )
}

METRICS: tuple[str, ...] = tuple(PLATFORM_RULES)

# Which reading field feeds each glucose metric, by glucose_context.
GLUCOSE_CONTEXTS = ("fasting", "random", "post_meal_1h", "post_meal_2h", "unknown")
GLUCOSE_METRIC_BY_CONTEXT = {
    "fasting": "glucose_fasting",
    "post_meal_1h": "glucose_post_meal_1h",
    "post_meal_2h": "glucose_post_meal_2h",
    "random": "glucose_random",
    "unknown": "glucose_random",
}

# The vitals the net looks for on every reading, for ``missing`` and
# ``completeness``. Named by the reading field, not the metric: a missing
# glucose is "blood_glucose", whichever context it would have had.
EXPECTED_INPUTS: tuple[str, ...] = (
    "systolic_bp",
    "diastolic_bp",
    "heart_rate",
    "respiratory_rate",
    "body_temp_f",
    "spo2",
    "hemoglobin",
    "blood_glucose",
)

_INPUT_METRIC = {
    "systolic_bp": "systolic_bp",
    "diastolic_bp": "diastolic_bp",
    "heart_rate": "heart_rate",
    "respiratory_rate": "respiratory_rate",
    "body_temp_f": "body_temp_c",
    "spo2": "spo2",
    "hemoglobin": "hemoglobin",
}


def fahrenheit_to_celsius(value: float) -> float:
    # Rounded to 2 dp so float noise cannot move 100.4 °F (= 38.0 °C) across
    # the >38 line.
    return round((float(value) - 32.0) * 5.0 / 9.0, 2)


def trimester(gestational_weeks: int | None) -> int | None:
    """1, 2 or 3 from completed weeks; None when unknown. The 14+0 / 28+0
    boundaries are the conventional ones (WHO does not define them in Table 3)."""
    if gestational_weeks is None:
        return None
    if gestational_weeks < T2_FIRST_WEEK:
        return 1
    if gestational_weeks < T3_FIRST_WEEK:
        return 2
    return 3


def platform_rule(metric: str, gestational_weeks: int | None = None) -> MetricRule:
    """The platform rule for ``metric``; hemoglobin follows the trimester."""
    rule = PLATFORM_RULES[metric]
    if metric == "hemoglobin" and trimester(gestational_weeks) == 2:
        return MetricRule(**{**rule.__dict__, "normal_min": HB_T2_NORMAL_MIN})
    return rule


# ── Levels ───────────────────────────────────────────────────────────────────


def is_severe_high(rule: MetricRule, value: float) -> bool:
    if rule.severe_high is None:
        return False
    return value >= rule.severe_high if rule.severe_high_inclusive else value > rule.severe_high


def is_severe_low(rule: MetricRule, value: float) -> bool:
    return rule.severe_low is not None and value < rule.severe_low


def classify(rule: MetricRule, value: float, normal_min: float | None, normal_max: float | None) -> tuple[str, str]:
    """``(level, band)`` for one value. Severe lines always come from ``rule``;
    the normal range may be a custom one."""
    if is_severe_low(rule, value):
        return HIGH, "severe_low"
    if is_severe_high(rule, value):
        return HIGH, "severe_high"
    if normal_min is not None and value < normal_min:
        return MEDIUM, "below_normal"
    if normal_max is not None and value > normal_max:
        return MEDIUM, "above_normal"
    return LOW, "normal"


def merged_bounds(
    rule: MetricRule, normal_min: float | None, normal_max: float | None
) -> tuple[float | None, float | None]:
    """A custom range with the platform's line filled in on any side it leaves
    NULL. A row saved before a side was checked (hemoglobin's high side and
    diastolic's low side were added on 21 Dec 2026) must not silence the new
    line for that hospital, branch or patient."""
    low = rule.normal_min if normal_min is None else normal_min
    high = rule.normal_max if normal_max is None else normal_max
    return low, high


def validate_custom_bounds(metric: str, normal_min: float | None, normal_max: float | None) -> list[str]:
    """Why a custom normal range for ``metric`` is refused (empty when fine).

    A custom range only moves the normal range: it must check exactly the
    sides the platform checks, and it must sit inside the severe lines --
    otherwise a hospital could set a "normal" that the guidelines call severe
    and silence the net. Hemoglobin is checked against its severe line only;
    the trimester-specific normal is the platform default a custom value replaces.

    A side with no severe line (hemoglobin's high side, diastolic's low side)
    has nothing to sit inside, so there the platform's own line is the limit: a
    custom range may narrow it, never move it outward.
    """
    rule = PLATFORM_RULES.get(metric)
    if rule is None:
        return [f"Unknown metric '{metric}'."]
    errors: list[str] = []
    for side, platform_value, custom in (("min", rule.normal_min, normal_min), ("max", rule.normal_max, normal_max)):
        if platform_value is None and custom is not None:
            errors.append(
                f"normal_{side} cannot be set for {rule.label}: that side is not checked (no published line)."
            )
        if platform_value is not None and custom is None:
            errors.append(f"normal_{side} is required for {rule.label}.")
    if errors:
        return errors
    if normal_min is not None and is_severe_low(rule, normal_min):
        errors.append(
            f"normal_min for {rule.label} must be at least {_fmt(rule.severe_low)} {rule.unit} (the severe line)."
        )
    if normal_max is not None and is_severe_high(rule, normal_max):
        op = "below" if rule.severe_high_inclusive else "at most"
        errors.append(
            f"normal_max for {rule.label} must be {op} {_fmt(rule.severe_high)} {rule.unit} (the severe line)."
        )
    if normal_min is not None and rule.severe_low is None and rule.normal_min is not None:
        if normal_min < rule.normal_min:
            errors.append(
                f"normal_min for {rule.label} cannot be below {_fmt(rule.normal_min)} {rule.unit}: no published "
                "severe line sits below it, so it cannot be loosened."
            )
    if normal_max is not None and rule.severe_high is None and rule.normal_max is not None:
        if normal_max > rule.normal_max:
            errors.append(
                f"normal_max for {rule.label} cannot be above {_fmt(rule.normal_max)} {rule.unit}: no published "
                "severe line sits above it, so it cannot be loosened."
            )
    if normal_min is not None and normal_max is not None and normal_min > normal_max:
        errors.append(f"normal_min for {rule.label} cannot be higher than normal_max.")
    return errors


def _fmt(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value:g}"


def _rule_text(rule: MetricRule, band: str, normal_min: float | None, normal_max: float | None) -> str:
    if band == "severe_low":
        return f"{rule.label} below {_fmt(rule.severe_low)} {rule.unit}"
    if band == "severe_high":
        op = ">=" if rule.severe_high_inclusive else ">"
        return f"{rule.label} {op} {_fmt(rule.severe_high)} {rule.unit}"
    if band == "below_normal":
        return f"{rule.label} below the normal minimum {_fmt(normal_min)} {rule.unit}"
    if band == "above_normal":
        return f"{rule.label} above the normal maximum {_fmt(normal_max)} {rule.unit}"
    return f"{rule.label} within {_fmt(normal_min)}-{_fmt(normal_max)} {rule.unit}"


def _source_keys(rule: MetricRule, band: str, bound_level: str) -> tuple[str, ...]:
    if band in ("below_normal", "above_normal") and bound_level != "platform":
        # The line that fired is the hospital's own normal range.
        return ()
    side = {
        "severe_low": "severe_low",
        "severe_high": "severe_high",
        "below_normal": "medium_low",
        "above_normal": "medium_high",
    }[band]
    keys = rule.sources.get(side, ())
    if not keys and side == "medium_low":
        keys = rule.sources.get("severe_low", ())
    return keys


def _source_text(keys: Iterable[str], bound_level: str) -> str:
    keys = tuple(keys)
    if not keys:
        return f"{bound_level} data bound"
    return "; ".join(f"{SOURCES[k].key}: {SOURCES[k].detail}" for k in keys)


def evaluate(
    values: Mapping[str, Any],
    *,
    gestational_weeks: int | None = None,
    bounds: Mapping[str, Mapping[str, Any]] | None = None,
    carried_forward: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run the net over one reading.

    ``values``: reading fields -- ``systolic_bp``, ``diastolic_bp``,
    ``heart_rate``, ``respiratory_rate``, ``body_temp_f`` (°F, converted
    here), ``spo2``, ``hemoglobin``, ``blood_glucose`` and ``glucose_context``.
    Missing entries as None or absent.

    ``bounds``: effective normal ranges by metric, ``{metric: {"normal_min",
    "normal_max", "source_level"}}``. A metric not given uses the platform rule.

    ``carried_forward``: ``{field: {...}}`` for values that were not measured
    on this reading but carried from an earlier test (hemoglobin, glucose).
    Copied into each reason so alerting can tell a fresh breach from a
    standing one.

    Returns ``level`` (None when nothing was checkable), ``metrics`` (per
    metric: value, unit, level, band, normal range and where it came from),
    ``reasons`` (one per non-Low metric: ``metric, value, unit, band, rule,
    source, level``), ``checked``, ``missing`` and ``completeness``.
    """
    bounds = bounds or {}
    carried_forward = carried_forward or {}
    metrics: dict[str, dict[str, Any]] = {}
    reasons: list[dict[str, Any]] = []
    checked: list[str] = []
    missing: list[str] = []

    def run(input_field: str, metric: str, raw_value: Any) -> None:
        rule = platform_rule(metric, gestational_weeks)
        value = float(raw_value)
        if metric == "body_temp_c":
            value = fahrenheit_to_celsius(value)
        bound = bounds.get(metric)
        if bound is not None and bound.get("source_level", "platform") != "platform":
            normal_min, normal_max = bound.get("normal_min"), bound.get("normal_max")
            normal_min = None if normal_min is None else float(normal_min)
            normal_max = None if normal_max is None else float(normal_max)
            normal_min, normal_max = merged_bounds(rule, normal_min, normal_max)
            bound_level = bound["source_level"]
        else:
            normal_min, normal_max, bound_level = rule.normal_min, rule.normal_max, "platform"
        level, band = classify(rule, value, normal_min, normal_max)
        metrics[metric] = {
            "input": input_field,
            "value": value,
            "unit": rule.unit,
            "level": level,
            "band": band,
            "normal_min": normal_min,
            "normal_max": normal_max,
            "bound_source": bound_level,
            "group": rule.group,
        }
        checked.append(input_field)
        if level == LOW:
            return
        keys = _source_keys(rule, band, bound_level)
        reason: dict[str, Any] = {
            "metric": metric,
            "label": rule.label,
            "plain_label": rule.plain_label,
            "value": value,
            "unit": rule.unit,
            "band": band,
            "level": level,
            "rule": _rule_text(rule, band, normal_min, normal_max),
            "source": _source_text(keys, bound_level),
            "source_keys": list(keys),
            "bound_source": bound_level,
            "carried_forward": input_field in carried_forward,
        }
        if input_field in carried_forward:
            reason["measured_at"] = carried_forward[input_field].get("measured_at")
        reasons.append(reason)

    for input_field in EXPECTED_INPUTS:
        raw = values.get(input_field)
        if raw is None:
            missing.append(input_field)
            continue
        if input_field == "blood_glucose":
            context = values.get("glucose_context") or "unknown"
            run(input_field, GLUCOSE_METRIC_BY_CONTEXT.get(context, "glucose_random"), raw)
        else:
            run(input_field, _INPUT_METRIC[input_field], raw)

    level = overall_level(metrics.values())
    if not checked:
        completeness = NONE
    elif missing:
        completeness = PARTIAL
    else:
        completeness = COMPLETE
    return {
        "level": level,
        "metrics": metrics,
        "reasons": reasons,
        "checked": checked,
        "missing": missing,
        "completeness": completeness,
    }


def overall_level(metric_results: Iterable[Mapping[str, Any]]) -> str | None:
    """One High, or Medium on two or more parameters, is High; one Medium is
    Medium; otherwise Low. ``None`` when nothing was checked."""
    by_group: dict[str, str] = {}
    for result in metric_results:
        group, level = result["group"], result["level"]
        by_group[group] = max_level(by_group.get(group), level) or level
    if not by_group:
        return None
    levels = list(by_group.values())
    if HIGH in levels or levels.count(MEDIUM) >= 2:
        return HIGH
    if MEDIUM in levels:
        return MEDIUM
    return LOW


def max_level(*levels: str | None) -> str | None:
    """The most severe of ``levels``, ignoring None; None when all are None."""
    present = [level for level in levels if level]
    if not present:
        return None
    return max(present, key=lambda level: SEVERITY[level])


# ── Reference table (served by GET /api/meta/safety-thresholds/) ─────────────


def reference_table() -> dict[str, Any]:
    """The platform table as plain data, with every source and its status."""
    rows = []
    for rule in PLATFORM_RULES.values():
        rows.append(
            {
                "metric": rule.metric,
                "label": rule.label,
                "unit": rule.unit,
                "group": rule.group,
                "normal_min": rule.normal_min,
                "normal_max": rule.normal_max,
                "severe_low": rule.severe_low,
                "severe_high": rule.severe_high,
                "severe_high_operator": ">=" if rule.severe_high_inclusive else ">",
                "low_side_checked": rule.normal_min is not None,
                "high_side_checked": rule.normal_max is not None,
                "sources": {side: list(keys) for side, keys in rule.sources.items()},
                "notes": rule.notes,
            },
        )
    return {
        "levels": {
            LOW: "Inside the effective normal range.",
            MEDIUM: "Outside the normal range but inside the guideline's severe lines.",
            HIGH: "Past a severe line.",
        },
        "overall_rule": (
            "One High, or Medium on two or more parameters, makes the reading High; one Medium makes it Medium; "
            "otherwise Low (MEOWS: 1 red or 2 yellow). Systolic and diastolic count as one blood-pressure parameter."
        ),
        "hemoglobin_by_trimester": {
            "trimester_1": {"weeks": "0+0 to 13+6", "normal_min": HB_T1_T3_NORMAL_MIN},
            "trimester_2": {"weeks": "14+0 to 27+6", "normal_min": HB_T2_NORMAL_MIN},
            "trimester_3": {"weeks": "28+0 onwards", "normal_min": HB_T1_T3_NORMAL_MIN},
            "unknown": {"normal_min": HB_T1_T3_NORMAL_MIN},
            "severe_below": HB_SEVERE,
            "normal_max": HB_HIGH_NORMAL_MAX,
        },
        "glucose_context_metric": GLUCOSE_METRIC_BY_CONTEXT,
        "temperature_note": "Readings are stored in °F; the net converts to °C before comparing.",
        "custom_bounds_rule": (
            "Hospitals, branches and patients may set a custom normal range. It must check the same sides as the "
            "platform and sit inside the severe lines; the severe lines themselves never change. On a side with no "
            "severe line it may only narrow the platform's range."
        ),
        "metrics": rows,
        "sources": [
            {"key": s.key, "citation": s.citation, "detail": s.detail, "status": s.status} for s in SOURCES.values()
        ],
        "disclaimer": (
            "These thresholds come from published guidelines and builder's calls recorded in the Phase 3 design "
            "document. They have not been reviewed by an obstetrician and must be before clinical use."
        ),
    }
