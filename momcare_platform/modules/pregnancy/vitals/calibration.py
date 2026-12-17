"""Cuff calibration of the band (Phase 15): record, match, report.

A clinician measures her blood pressure and pulse with a reference cuff while
she wears the band and records it here. The server pairs it with the band's
5-minute window covering that moment (``ingestion.py`` made the window: heart
rate is the window's median, blood pressure the last valid pair measured in
it) and stores both sides and their differences (band minus cuff).

The report is plain statistics over those pairs (``agreement.py``), judged
against **ISO 81060-2:2018 criterion 1** -- "the mean of the differences
between the device and the reference shall be within +/-5 mmHg with a standard
deviation of no more than 8 mmHg" -- for systolic and diastolic separately.

What this is not: a formal ISO 81060-2 validation. That standard is written for
cuff devices and prescribes the population (85 subjects, with sex, cuff-size
and blood-pressure distributions, and its own rules for pregnant women), the
reference method (two trained observers by auscultation), the sequence of
measurements and criterion 2 (a per-subject test). None of that is checked
here; the report says so in every response. It is a screening of how the band
agrees with the cuffs hospitals already use, so the team can tell early that a
model or firmware is unfit -- and it is the evidence the approved-model list
(``approvals.py``) can link.

**Minimum sample.** No pass or fail is computed below **255 blood-pressure
pairs from at least 85 different women**: the standard's own minimum (85
subjects x 3 paired determinations). Below it the result is
``insufficient_data`` -- a pass from a handful of pairs would be noise that
reads as approval.

Heart rate is reported (bias, SD, limits of agreement) but not judged: no
criterion for a wrist band's pulse against a cuff's pulse reading has been
adopted (design doc, Deferred).
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from momcare_platform.core.common.people import related_or_none
from momcare_platform.modules.pregnancy.vitals.agreement import agreement
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceCalibrationCheck, VitalReading

STANDARD = "ISO 81060-2:2018"
STANDARD_TITLE = (
    "ISO 81060-2:2018 Non-invasive sphygmomanometers -- Part 2: Clinical investigation of intermittent "
    "automated measurement type"
)
CRITERION_1_MAX_BIAS = 5.0  # mmHg, absolute mean difference
CRITERION_1_MAX_SD = 8.0  # mmHg
MIN_SUBJECTS = 85
MIN_PAIRS = 255  # 85 subjects x 3 paired determinations
PAIRS_PER_SUBJECT = 3  # ISO 81060-2: three paired determinations a woman
NOT_A_VALIDATION = (
    "Screening against ISO 81060-2:2018 criterion 1 only. Not a formal validation: the standard's population, "
    "reference method (two observers, auscultation), measurement sequence, pregnancy requirements and "
    "criterion 2 are not checked. Not reviewed by an obstetrician or a clinical engineer."
)

SCREEN_PASS = "pass"
SCREEN_FAIL = "fail"
SCREEN_INSUFFICIENT = "insufficient_data"


@dataclass
class CalibrationError(Exception):
    detail: str
    status: int = 400
    code: str = ""

    def __str__(self) -> str:
        return self.detail


def find_window(device: Device, measured_at, readings) -> VitalReading | None:
    """The band's window covering ``measured_at`` (start inclusive, end
    exclusive), among ``readings`` -- already scoped to the caller's hospital.
    An empty window has nothing to compare."""
    return (
        readings.filter(
            device=device,
            source=VitalReading.SOURCE_DEVICE,
            window_start__lte=measured_at,
            window_end__gt=measured_at,
        )
        .exclude(window_quality=VitalReading.QUALITY_EMPTY)
        .order_by("-window_start")
        .first()
    )


def _apply_match(check: DeviceCalibrationCheck, reading: VitalReading) -> None:
    """Copy the band's side onto the check. Copies, not joins: after a
    transfer the measuring hospital can no longer read her readings."""
    check.match_status = DeviceCalibrationCheck.MATCH_MATCHED
    check.band_reading = reading
    check.window_start = reading.window_start
    check.pregnancy_id = reading.pregnancy_id
    check.patient_id = reading.pregnancy.patient_id
    # The firmware that made THIS window; blank means it was not reported.
    # Never the band's current firmware: an old window must not count as
    # evidence for firmware it was not made by.
    check.firmware = reading.device_firmware
    check.device_model_id = check.device.model_id
    check.band_systolic = reading.systolic_bp
    check.band_diastolic = reading.diastolic_bp
    check.band_heart_rate = reading.heart_rate
    bp_counts = (reading.sample_counts or {}).get("bp") or {}
    measured = parse_datetime(bp_counts["measured_at"]) if bp_counts.get("measured_at") else None
    check.band_bp_measured_at = measured if reading.systolic_bp is not None else None
    check.bp_gap_seconds = (
        round((check.band_bp_measured_at - check.measured_at).total_seconds())
        if check.band_bp_measured_at is not None
        else None
    )

    def diff(band, reference) -> Decimal | None:
        if band is None or reference is None:
            return None
        return Decimal(str(band)) - Decimal(str(reference))

    check.diff_systolic = diff(check.band_systolic, check.reference_systolic)
    check.diff_diastolic = diff(check.band_diastolic, check.reference_diastolic)
    check.diff_heart_rate = diff(check.band_heart_rate, check.reference_heart_rate)
    check.matched_at = timezone.now()


# Every field ``_apply_match`` writes (``rematch`` saves only these).
MATCH_FIELDS = [
    "match_status",
    "band_reading",
    "window_start",
    "pregnancy",
    "patient",
    "firmware",
    "device_model",
    "band_systolic",
    "band_diastolic",
    "band_heart_rate",
    "band_bp_measured_at",
    "bp_gap_seconds",
    "diff_systolic",
    "diff_diastolic",
    "diff_heart_rate",
    "matched_at",
]


@transaction.atomic
def record_check(*, organization_id, device: Device, data: dict, readings, recorded_by) -> DeviceCalibrationCheck:
    """Store a cuff measurement and match it to the band window covering it.

    ``device`` and ``readings`` arrive scoped to the caller's hospital. When no
    window covers the time yet (her phone was offline and will upload later),
    the check is kept as ``no_window`` and can be matched later
    (``rematch``); it then needs the band to be on one of this hospital's
    pregnancies now, so the check still names whose wrist it was.
    """
    # One check per band and moment: a double-submitted form must not count
    # twice. The band's row lock serialises two submits of the same check.
    Device.objects.select_for_update().filter(pk=device.pk).first()
    if DeviceCalibrationCheck.objects.filter(
        device=device, measured_at=data["measured_at"], voided_at__isnull=True
    ).exists():
        raise CalibrationError(
            "A check of this band at this moment is already recorded.", status=409, code="duplicate_check"
        )
    reading = find_window(device, data["measured_at"], readings)
    pregnancy = reading.pregnancy if reading is not None else None
    # Without a window, the current wearer is named only for a moment after
    # the band was put on her: before that it was on someone else (or nobody),
    # and no window from before her assignment can ever be matched.
    wearing_then = device.assigned_at is None or data["measured_at"] >= device.assigned_at
    if pregnancy is None and device.is_assigned and wearing_then:
        pregnancy = device.assigned_pregnancy
        if pregnancy is not None and pregnancy.patient.location.organization_id != organization_id:
            pregnancy = None
    if pregnancy is None:
        raise CalibrationError(
            "This band has no window at that time and is not on a patient of your hospital.",
            code="no_wearer",
        )
    check = DeviceCalibrationCheck(
        organization_id=organization_id,
        device=device,
        pregnancy=pregnancy,
        patient_id=pregnancy.patient_id,
        device_model_id=device.model_id,
        firmware=device.firmware,
        measured_at=data["measured_at"],
        reference_method=data.get("reference_method") or DeviceCalibrationCheck.METHOD_AUTOMATED_CUFF,
        reference_device=data["reference_device"],
        reference_systolic=data.get("reference_systolic"),
        reference_diastolic=data.get("reference_diastolic"),
        reference_heart_rate=data.get("reference_heart_rate"),
        notes=data.get("notes") or "",
        recorded_by=recorded_by,
    )
    if reading is not None:
        _apply_match(check, reading)
    check.save()
    return check


@transaction.atomic
def rematch(check: DeviceCalibrationCheck, readings) -> DeviceCalibrationCheck:
    """Try again to find the window (the band's upload may have been late).
    Only the same woman's windows count: the check named her when it was taken.

    Re-read under a lock and saved field by field: a void committed while
    this ran must not be written back to empty."""
    check = DeviceCalibrationCheck.objects.select_for_update(of=("self",)).get(pk=check.pk)
    if check.voided_at is not None:
        raise CalibrationError("This check was voided.", status=409, code="voided")
    if check.match_status == DeviceCalibrationCheck.MATCH_MATCHED:
        return check
    device = related_or_none(check, "device")
    if device is None:
        # The band was lent back or unpaired: this hospital can no longer read it.
        raise CalibrationError("This band is no longer visible to your hospital.", status=409, code="band_unavailable")
    reading = find_window(device, check.measured_at, readings.filter(pregnancy_id=check.pregnancy_id))
    if reading is not None:
        _apply_match(check, reading)
        check.save(update_fields=MATCH_FIELDS)
    return check


@transaction.atomic
def void_check(check: DeviceCalibrationCheck, *, by, reason: str) -> DeviceCalibrationCheck:
    check = DeviceCalibrationCheck.objects.select_for_update(of=("self",)).get(pk=check.pk)
    if check.voided_at is not None:
        raise CalibrationError("This check is already voided.", status=409, code="already_voided")
    check.voided_at = timezone.now()
    check.voided_by = by
    check.void_reason = reason
    check.save(update_fields=["voided_at", "voided_by", "void_reason"])
    return check


def iso_81060_2_criterion_1(stats: dict, *, pairs: int, subjects: int, differences=None) -> dict:
    """Criterion 1 for one of systolic / diastolic, with the minimum sample.
    Judged on the unrounded mean and SD of ``differences`` when given (review
    batch 62: a bias of 5.004 mmHg rounds to 5.00 and read as met)."""
    out = {
        "max_abs_bias": CRITERION_1_MAX_BIAS,
        "max_sd": CRITERION_1_MAX_SD,
        "min_pairs": MIN_PAIRS,
        "min_subjects": MIN_SUBJECTS,
        "met": None,
        "reason": "",
    }
    if pairs < MIN_PAIRS or subjects < MIN_SUBJECTS:
        out["reason"] = (
            f"Not judged: {pairs} pairs from {subjects} women; at least {MIN_PAIRS} pairs from "
            f"{MIN_SUBJECTS} women are needed."
        )
        return out
    bias, sd = stats["bias"], stats["sd"]
    if differences is not None:
        values = [float(d) for d in differences]
        if len(values) >= 2:
            bias, sd = statistics.fmean(values), statistics.stdev(values)
    met = abs(bias) <= CRITERION_1_MAX_BIAS and sd <= CRITERION_1_MAX_SD
    out["met"] = met
    out["reason"] = (
        f"Mean difference {stats['bias']:+.2f} mmHg (limit +/-{CRITERION_1_MAX_BIAS:g}), "
        f"SD {stats['sd']:.2f} mmHg (limit {CRITERION_1_MAX_SD:g})."
    )
    return out


def report(checks, *, include_hospitals: bool = False) -> dict:
    """Agreement of band against cuff over ``checks`` (already scoped and
    filtered by the caller). Voided checks never count; unmatched ones are
    counted but have nothing to compare."""
    active = checks.filter(voided_at__isnull=True)
    matched = list(
        active.filter(match_status=DeviceCalibrationCheck.MATCH_MATCHED)
        .order_by("created_at", "id")
        .values_list(
            "patient_id",
            "organization_id",
            "diff_systolic",
            "diff_diastolic",
            "diff_heart_rate",
            "bp_gap_seconds",
            "band_reading_id",
            "id",
        )
    )

    # One pair per band window and per vital. A window holds one band value,
    # so three cuff readings taken during it are one band measurement, not
    # three: counted as three, 85 band values could pass the 255-pair gate.
    # The cuff reading closest in time to the band's own measurement is kept,
    # chosen among the checks that carry that vital (review batch 52: a
    # pulse-only check closer in time dropped the window's BP pair).
    def one_per_window(candidates):
        best: dict = {}
        for row in candidates:
            key = row[6] or row[7]
            gap = abs(row[5]) if row[5] is not None else float("inf")
            if key not in best or gap < best[key][0]:
                best[key] = (gap, row)
        return [kept for _, kept in best.values()]

    rows = one_per_window(matched)
    same_window = len(matched) - len(rows)
    bp_windows = one_per_window(row for row in matched if row[2] is not None and row[3] is not None)
    hr_rows = one_per_window(row for row in matched if row[4] is not None)
    # ISO 81060-2's 255 pairs are 85 women x 3: at most three pairs a woman
    # (her closest in time), and a woman counts as a subject only with three
    # (review batch 52: one woman's 171 pairs plus 84 women's one each passed).
    per_woman: dict = {}
    for row in bp_windows:
        per_woman.setdefault(row[0], []).append(row)
    bp_rows = []
    bp_subjects = 0
    for own in per_woman.values():
        own.sort(key=lambda row: abs(row[5]) if row[5] is not None else float("inf"))
        bp_rows.extend(own[:PAIRS_PER_SUBJECT])
        bp_subjects += len(own) >= PAIRS_PER_SUBJECT
    systolic = agreement(float(row[2]) for row in bp_rows)
    diastolic = agreement(float(row[3]) for row in bp_rows)
    systolic["criterion_1"] = iso_81060_2_criterion_1(
        systolic, pairs=len(bp_rows), subjects=bp_subjects, differences=[row[2] for row in bp_rows]
    )
    diastolic["criterion_1"] = iso_81060_2_criterion_1(
        diastolic, pairs=len(bp_rows), subjects=bp_subjects, differences=[row[3] for row in bp_rows]
    )
    heart_rate = agreement(float(row[4]) for row in hr_rows)
    heart_rate["criterion"] = None
    heart_rate["note"] = "Reported only: no accuracy criterion for band pulse against cuff pulse has been adopted."

    verdicts = (systolic["criterion_1"]["met"], diastolic["criterion_1"]["met"])
    if None in verdicts:
        result = SCREEN_INSUFFICIENT
    elif all(verdicts):
        result = SCREEN_PASS
    else:
        result = SCREEN_FAIL
    gaps = [abs(row[5]) for row in bp_rows if row[5] is not None]
    counts = {
        "checks": active.count(),
        "matched": len(matched),
        "same_window": same_window,
        "unmatched": active.exclude(match_status=DeviceCalibrationCheck.MATCH_MATCHED).count(),
        "voided": checks.filter(voided_at__isnull=False).count(),
        "bp_pairs": len(bp_rows),
        "bp_subjects": bp_subjects,
        "heart_rate_pairs": heart_rate["n"],
    }
    if include_hospitals:
        counts["hospitals"] = len({row[1] for row in rows})
    return {
        "standard": {
            "name": STANDARD,
            "title": STANDARD_TITLE,
            "criterion": (
                f"Criterion 1: mean difference within +/-{CRITERION_1_MAX_BIAS:g} mmHg and SD at most "
                f"{CRITERION_1_MAX_SD:g} mmHg, systolic and diastolic separately."
            ),
            "minimum_sample": f"{MIN_PAIRS} pairs from at least {MIN_SUBJECTS} women",
            "statement": NOT_A_VALIDATION,
        },
        "difference": "band minus cuff",
        "counts": counts,
        "systolic": systolic,
        "diastolic": diastolic,
        "heart_rate": heart_rate,
        "bp_gap_seconds": {
            "median": statistics.median(gaps) if gaps else None,
            "max": max(gaps) if gaps else None,
        },
        "screening_result": result,
    }


def filter_checks(checks, params) -> tuple[Any, dict]:
    """Apply ``model``, ``firmware`` and ``device`` filters (each optional).
    ``firmware=`` with an empty value means "reported no firmware"."""
    applied: dict = {"model": None, "firmware": None, "device": None}
    model = (params.get("model") or "").strip()
    if model:
        checks = checks.filter(device_model_id=model)
        applied["model"] = model
    if "firmware" in params:
        firmware = (params.get("firmware") or "").strip()
        checks = checks.filter(firmware=firmware)
        applied["firmware"] = firmware
    device = (params.get("device") or "").strip()
    if device:
        checks = checks.filter(device_id=device)
        applied["device"] = device
    return checks, applied
