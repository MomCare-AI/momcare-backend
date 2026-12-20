"""Band data ingestion: one reading per 300-second window (Phase 5).

The band samples heart rate, SpO2, skin temperature and respiratory rate about
once a second. Her phone collects 300 seconds of that into a *window* and
forwards it (decision D4: the phone may forward band data; she can never type
or edit a value). The server turns each window into one ``VitalReading``:

- **Per-second vitals** (the window rule): values outside the plausibility
  range are dropped. If at least 150 of the 300 slots are usable, the window's
  value is their **median**; otherwise the vital is empty for that window and
  the reason is kept in ``sample_counts``/``window_quality``. The median, not
  the mean, because a few seconds of motion artefact (a spike to 180 bpm while
  she lifts a bucket) drag a mean far from her real rate and barely move a
  median -- the paper's example is 84 bpm by median against 92.5 by mean.
- **Blood pressure** is a spot measurement, not a stream: the last valid pair
  measured inside the window is used.
- **Stress and activity** (D20) arrive as band scores, one per window (the
  phone sends the latest). The simulator emits the model's 0-10 scale
  directly; Phase 15 maps the real band's measures onto it (design doc).
- **Steps and sleep minutes** are stored for display, not scored.

Each stored window is scored by the Phase 3 engine through the normal
``post_save`` signal, so a late or out-of-order window gets its own risk row
judged against what stood at its own moment.

Idempotent on (device, window_start): a repeated window returns the reading
already stored, and a database constraint backs this up when two uploads race.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from momcare_platform.core.common.validators import RECORDED_AT_SKEW, VITAL_LIMITS, validate_version
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceEvent, VitalReading

WINDOW_SECONDS = 300


def _moment(value):
    """An ISO 8601 string as a datetime, else None. ``parse_datetime`` raises on
    a well-formed but impossible value (2026-02-30T25:00Z) -- a 500 before."""
    if not isinstance(value, str):
        return None
    try:
        return parse_datetime(value)
    except ValueError:
        return None


WINDOW = timedelta(seconds=WINDOW_SECONDS)
# At least half the window must be usable before a median means anything
# (roadmap Phase 5 / the paper's window rule).
MIN_USABLE_SAMPLES = 150
MAX_WINDOWS_PER_BATCH = 12  # one hour
MAX_BP_PER_WINDOW = 60
# Largest accepted request body after decompression. 12 windows x 4 streams x
# 300 values is ~15,000 numbers, about 100 KB as JSON; 1 MB leaves room for
# formatting while stopping a gzip bomb long before it can hurt a worker.
MAX_BODY_BYTES = 1024 * 1024


def _f_to_c(value: Decimal) -> float:
    return float((value - 32) * 5 / 9)


# Plausibility limits per streamed vital, in the unit the band sends.
# Reused from the platform's one table (core/common/validators.VITAL_LIMITS),
# so a window can never hold a value a staff member could not type in either.
# Temperature: the band sends degrees Celsius (every wearable sensor does);
# the limits are VITAL_LIMITS' Fahrenheit range converted, and the median is
# converted to Fahrenheit for storage, because the model and every clinical
# threshold work in Fahrenheit (VitalReading's docstring).
STREAM_LIMITS: dict[str, tuple[float, float]] = {
    "heart_rate": (float(VITAL_LIMITS["heart_rate"][0]), float(VITAL_LIMITS["heart_rate"][1])),
    "spo2": (float(VITAL_LIMITS["spo2"][0]), float(VITAL_LIMITS["spo2"][1])),
    "temperature": (_f_to_c(VITAL_LIMITS["body_temp_f"][0]), _f_to_c(VITAL_LIMITS["body_temp_f"][1])),
    "respiratory_rate": (
        float(VITAL_LIMITS["respiratory_rate"][0]),
        float(VITAL_LIMITS["respiratory_rate"][1]),
    ),
}
# Payload key -> VitalReading column.
STREAM_FIELDS = {
    "heart_rate": "heart_rate",
    "spo2": "spo2",
    "temperature": "body_temp_f",
    "respiratory_rate": "respiratory_rate",
}
BP_LIMITS = {
    "systolic": (float(VITAL_LIMITS["systolic_bp"][0]), float(VITAL_LIMITS["systolic_bp"][1])),
    "diastolic": (float(VITAL_LIMITS["diastolic_bp"][0]), float(VITAL_LIMITS["diastolic_bp"][1])),
}
SCORE_LIMITS = (float(VITAL_LIMITS["stress_score"][0]), float(VITAL_LIMITS["stress_score"][1]))
# Not clinical lines -- plausibility for display values (builder's call): a
# person walks at most ~4 steps a second (1,200 in five minutes); 3,000 leaves
# room for running. Sleep is minutes asleep within this 5-minute window.
STEPS_MAX = 3000
SLEEP_MAX = 5


class WindowPayloadError(ValueError):
    """The batch is malformed (a client bug): the whole request is refused."""


def _is_number(value: Any) -> bool:
    # bool is an int in Python; a band never means True by 1 bpm. A 400-digit
    # integer is no measurement either, and float() of it raised OverflowError.
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return not isinstance(value, int) or abs(value) < 10**12


def window_value(samples: list, low: float, high: float) -> tuple[float | None, dict]:
    """The window rule for one streamed vital.

    Returns ``(median or None, counts)``. Nulls and values outside
    ``[low, high]`` are unusable; fewer than ``MIN_USABLE_SAMPLES`` usable
    values give None -- never a median of a handful of seconds.
    """
    received = [v for v in samples if v is not None]
    usable = [float(v) for v in received if low <= v <= high]
    counts = {
        "slots": WINDOW_SECONDS,
        "received": len(received),
        "usable": len(usable),
        "implausible": len(received) - len(usable),
    }
    if len(usable) < MIN_USABLE_SAMPLES:
        counts["used"] = False
        return None, counts
    counts["used"] = True
    return statistics.median(usable), counts


def _decimal(value: float) -> Decimal:
    return Decimal(str(round(value, 2)))


@dataclass
class ParsedWindow:
    window_start: datetime
    samples: dict[str, list]
    bp: list[dict]
    stress_score: Any = None
    activity_score: Any = None
    steps: Any = None
    sleep_minutes: Any = None
    errors: list[str] = field(default_factory=list)

    @property
    def window_end(self) -> datetime:
        return self.window_start + WINDOW


VERSION_KEYS = ("firmware", "hardware_version", "app_version")


def parse_device_info(data: Any) -> dict[str, str]:
    """The optional ``device`` object of a batch (Phase 15): what the band and
    the app report about their versions at upload time. Checked like the rest
    of the batch: a malformed value refuses the whole request."""
    info = data.get("device") if isinstance(data, dict) else None
    if info is None:
        return {}
    if not isinstance(info, dict):
        raise WindowPayloadError("device must be an object.")
    unknown = set(info) - set(VERSION_KEYS)
    if unknown:
        raise WindowPayloadError(f"device: unknown field(s) {sorted(unknown)}.")
    out: dict[str, str] = {}
    for key in VERSION_KEYS:
        value = info.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise WindowPayloadError(f"device.{key} must be a string.")
        try:
            validate_version(value)
        except DjangoValidationError as exc:
            raise WindowPayloadError(f"device.{key}: {exc.messages[0]}") from exc
        out[key] = value.strip()
    return out


def parse_batch(data: Any) -> list[ParsedWindow]:
    """Check the batch's shape. A malformed batch is a client bug, so it is
    refused whole (400) and nothing is stored; implausible *values* are not
    errors -- they are dropped by the window rule and counted."""
    if not isinstance(data, dict) or not isinstance(data.get("windows"), list):
        raise WindowPayloadError('Send {"windows": [...]} with 1 to 12 windows.')
    unknown_top = set(data) - {"windows", "device"}
    if unknown_top:
        raise WindowPayloadError(f"unknown field(s) {sorted(unknown_top)}.")
    raw_windows = data["windows"]
    if not 1 <= len(raw_windows) <= MAX_WINDOWS_PER_BATCH:
        raise WindowPayloadError(f"Send between 1 and {MAX_WINDOWS_PER_BATCH} windows per request.")

    parsed: list[ParsedWindow] = []
    seen: set[datetime] = set()
    for index, raw in enumerate(raw_windows):
        where = f"windows[{index}]"
        if not isinstance(raw, dict):
            raise WindowPayloadError(f"{where} must be an object.")
        unknown = set(raw) - {
            "window_start",
            "samples",
            "bp",
            "stress_score",
            "activity_score",
            "steps",
            "sleep_minutes",
        }
        if unknown:
            raise WindowPayloadError(f"{where}: unknown field(s) {sorted(unknown)}.")
        start = _moment(raw.get("window_start"))
        if start is None or timezone.is_naive(start):
            raise WindowPayloadError(f"{where}.window_start must be an ISO 8601 date-time with a time zone.")
        if not 2000 <= start.year <= 2100:
            # 9999-12-31T23:58 overflowed when the window's end was computed.
            raise WindowPayloadError(f"{where}.window_start is not a plausible time.")
        if start in seen:
            raise WindowPayloadError(f"{where}.window_start appears twice in this batch.")
        seen.add(start)

        samples = raw.get("samples") or {}
        if not isinstance(samples, dict):
            raise WindowPayloadError(f"{where}.samples must be an object.")
        unknown = set(samples) - set(STREAM_LIMITS)
        if unknown:
            raise WindowPayloadError(f"{where}.samples: unknown vital(s) {sorted(unknown)}.")
        for name, values in samples.items():
            if not isinstance(values, list) or len(values) > WINDOW_SECONDS:
                raise WindowPayloadError(
                    f"{where}.samples.{name} must be a list of at most {WINDOW_SECONDS} values (one per second).",
                )
            if any(v is not None and not _is_number(v) for v in values):
                raise WindowPayloadError(f"{where}.samples.{name} may hold only numbers or null.")

        bp = raw.get("bp") or []
        if not isinstance(bp, list) or len(bp) > MAX_BP_PER_WINDOW:
            raise WindowPayloadError(f"{where}.bp must be a list of at most {MAX_BP_PER_WINDOW} measurements.")
        for j, entry in enumerate(bp):
            if not isinstance(entry, dict) or not {"systolic", "diastolic", "measured_at"} <= set(entry):
                raise WindowPayloadError(f"{where}.bp[{j}] needs systolic, diastolic and measured_at.")

        for name in ("stress_score", "activity_score", "steps", "sleep_minutes"):
            value = raw.get(name)
            if value is not None and not _is_number(value):
                raise WindowPayloadError(f"{where}.{name} must be a number or null.")

        parsed.append(
            ParsedWindow(
                window_start=start,
                samples=samples,
                bp=bp,
                stress_score=raw.get("stress_score"),
                activity_score=raw.get("activity_score"),
                steps=raw.get("steps"),
                sleep_minutes=raw.get("sleep_minutes"),
            ),
        )
    return parsed


def _last_valid_bp(window: ParsedWindow) -> tuple[dict | None, dict]:
    """The last valid pair measured inside the window."""
    valid: list[tuple[datetime, float, float]] = []
    for entry in window.bp:
        raw_systolic, raw_diastolic = entry.get("systolic"), entry.get("diastolic")
        if not (_is_number(raw_systolic) and _is_number(raw_diastolic)):
            continue
        systolic, diastolic = float(raw_systolic), float(raw_diastolic)  # type: ignore[arg-type]
        measured = _moment(entry.get("measured_at"))
        if (
            measured is not None
            and not timezone.is_naive(measured)
            and window.window_start <= measured <= window.window_end
            and BP_LIMITS["systolic"][0] <= systolic <= BP_LIMITS["systolic"][1]
            and BP_LIMITS["diastolic"][0] <= diastolic <= BP_LIMITS["diastolic"][1]
            and systolic > diastolic
        ):
            valid.append((measured, systolic, diastolic))
    counts: dict[str, Any] = {"received": len(window.bp), "valid": len(valid)}
    if not valid:
        return None, counts
    measured, systolic, diastolic = max(valid, key=lambda item: item[0])
    counts["measured_at"] = measured.isoformat()
    return {"systolic_bp": _decimal(systolic), "diastolic_bp": _decimal(diastolic)}, counts


def summarise_window(window: ParsedWindow) -> dict:
    """The VitalReading values for one window -- pure, no database."""
    values: dict[str, Any] = {}
    counts: dict[str, Any] = {}
    streams_used = 0
    for name, (low, high) in STREAM_LIMITS.items():
        median, vital_counts = window_value(window.samples.get(name) or [], low, high)
        counts[name] = vital_counts
        if median is None:
            continue
        streams_used += 1
        if name == "temperature":
            median = median * 9 / 5 + 32
        values[STREAM_FIELDS[name]] = _decimal(median)

    bp, bp_counts = _last_valid_bp(window)
    counts["bp"] = bp_counts
    if bp:
        values.update(bp)

    low, high = SCORE_LIMITS
    for payload_name, column in (("stress_score", "stress_score"), ("activity_score", "phys_activity_score")):
        raw = window.stress_score if payload_name == "stress_score" else window.activity_score
        ok = raw is not None and low <= raw <= high
        counts[payload_name] = {"received": raw is not None, "used": ok}
        if ok:
            values[column] = _decimal(raw)

    if window.steps is not None and 0 <= window.steps <= STEPS_MAX:
        values["steps"] = int(window.steps)
    if window.sleep_minutes is not None and 0 <= window.sleep_minutes <= SLEEP_MAX:
        values["sleep_minutes"] = int(window.sleep_minutes)

    measured = streams_used or any(k in values for k in ("systolic_bp", "stress_score", "phys_activity_score"))
    if streams_used == len(STREAM_LIMITS):
        quality = VitalReading.QUALITY_COMPLETE
    elif streams_used:
        quality = VitalReading.QUALITY_PARTIAL
    elif measured:
        quality = VitalReading.QUALITY_INSUFFICIENT
    else:
        quality = VitalReading.QUALITY_EMPTY
    return {"values": values, "sample_counts": counts, "window_quality": quality}


def _result(window: ParsedWindow, status: str, reading: VitalReading | None = None, reason: str = "") -> dict:
    assessment = None
    if reading is not None:
        assessment = reading.risk_assessments.order_by("-assessed_at").first()
    return {
        "window_start": window.window_start.isoformat(),
        "status": status,
        "reading_id": str(reading.pk) if reading else None,
        "risk_assessment_id": str(assessment.pk) if assessment else None,
        "final_risk_level": assessment.final_risk_level if assessment else None,
        "window_quality": reading.window_quality if reading else None,
        "unverified_device": reading.unverified_device if reading else None,
        "reason": reason or None,
    }


@transaction.atomic
def ingest_windows(device: Device, windows: list[ParsedWindow], *, now: datetime | None = None) -> list[dict]:
    """Store and score each window for the pregnancy wearing ``device``.

    One result per window, in the order sent: ``created``, ``duplicate`` (the
    stored result of an earlier upload) or ``rejected`` with a reason the phone
    can act on (drop it, do not retry). A window is rejected when it ends in
    the future, or started before the band was handed to her -- a band keeps its
    own buffer, and a previous wearer's data must never land on her record.
    """
    now = now or timezone.now()
    if device.assigned_pregnancy_id is None:
        raise ValueError("ingest_windows needs a device assigned to a pregnancy")
    # Review batch 51: the band's row locked for the whole upload. Two uploads
    # at once (a retrying phone, a shifted clock) both passed the overlap
    # check below and stored the same minutes twice; and an upload racing an
    # unpairing wrote to the pregnancy it was read with.
    locked = Device.objects.select_for_update(of=("self",)).filter(pk=device.pk).first()
    if (
        locked is None
        or locked.status != Device.STATUS_ASSIGNED
        or locked.paired_at is None
        or locked.assigned_pregnancy_id != device.assigned_pregnancy_id
    ):
        return [_result(window, "rejected", reason="This band is no longer paired to you.") for window in windows]
    pregnancy = device.assigned_pregnancy
    assert pregnancy is not None  # assigned_pregnancy_id checked above
    unverified = not device.is_verified
    # Review batch 62: a window buffered before the band last confirmed its OLD
    # firmware (the latest real change, one known version to another) was not
    # made by the firmware reported now: it keeps no firmware and, when the
    # model's validation is per firmware, is unverified -- it was stored as made
    # by the new firmware, read as verified and counted as calibration evidence.
    firmware_since = _old_firmware_confirmed_at(device)
    per_firmware = bool(device.model is not None and device.model.validated_firmware)
    results = []
    newest_data: datetime | None = None

    for window in windows:
        existing = VitalReading.objects.filter(device=device, window_start=window.window_start).first()
        if existing is not None:
            if existing.pregnancy_id != pregnancy.id:
                results.append(_result(window, "rejected", reason="This window was recorded before your pairing."))
            else:
                results.append(_result(window, "duplicate", existing))
            continue
        if window.window_end > now + RECORDED_AT_SKEW:
            results.append(_result(window, "rejected", reason="This window ends in the future."))
            continue
        # Review batch 57: a window that only ENDED after the hand-over was taken whole --
        # up to 299 of its seconds, and a BP spot reading, from the previous wearer
        # stored and scored on her record. Only windows wholly hers are kept.
        if locked.assigned_at and window.window_start < locked.assigned_at:
            results.append(_result(window, "rejected", reason="This window was recorded before your pairing."))
            continue
        # A window shifted by a few seconds (a retrying or buggy phone) is a
        # new window_start, so the idempotency key let each one become another
        # stored, scored reading of the same minutes (and counted toward the
        # alert's recovery). The band's minutes are recorded once.
        if VitalReading.objects.filter(
            device=device, window_start__lt=window.window_end, window_end__gt=window.window_start
        ).exists():
            results.append(_result(window, "rejected", reason="This window overlaps one already stored."))
            continue

        summary = summarise_window(window)
        older_firmware = firmware_since is not None and window.window_start < firmware_since
        try:
            # A savepoint: a racing duplicate rolls back only this window, and
            # the reading plus its risk row and alert stay one unit.
            with transaction.atomic():
                reading = VitalReading.objects.create(
                    pregnancy=pregnancy,
                    device=device,
                    source=VitalReading.SOURCE_DEVICE,
                    recorded_at=window.window_end,
                    window_start=window.window_start,
                    window_end=window.window_end,
                    sample_counts=summary["sample_counts"],
                    window_quality=summary["window_quality"],
                    unverified_device=unverified or (older_firmware and per_firmware),
                    device_firmware="" if older_firmware else device.firmware,
                    **summary["values"],
                )
        except IntegrityError:
            raced = VitalReading.objects.filter(device=device, window_start=window.window_start).first()
            if raced is None:
                raise
            results.append(_result(window, "duplicate", raced))
            continue
        results.append(_result(window, "created", reading))
        if reading.window_quality != VitalReading.QUALITY_EMPTY and (
            newest_data is None or window.window_end > newest_data
        ):
            newest_data = window.window_end

    update = {"last_seen_at": now, "connection_status": Device.CONNECTION_CONNECTED}
    Device.objects.filter(pk=device.pk).update(**update)
    if newest_data is not None:
        Device.objects.filter(pk=device.pk).filter(
            Q(last_data_at__isnull=True) | Q(last_data_at__lt=newest_data),
        ).update(last_data_at=newest_data)
        # Data is flowing again: the "no data" notice has done its job.
        DeviceEvent.objects.filter(
            device=device,
            event_type=DeviceEvent.TYPE_OFFLINE,
            resolved_at__isnull=True,
        ).update(resolved_at=now)
    device.refresh_from_db()
    return results


def _old_firmware_confirmed_at(device) -> datetime | None:
    """When the firmware before the band's latest real firmware change was last
    confirmed (the event's ``previous_report_at``; an older event without it:
    the change itself, the cautious bound). None = no such change."""
    event = (
        DeviceEvent.objects.filter(
            device=device, event_type=DeviceEvent.TYPE_VERSION_CHANGED, detail__from__has_key="firmware"
        )
        .exclude(detail__from__firmware="")
        .order_by("-created_at")
        .first()
    )
    if event is None:
        return None
    stamped = (event.detail or {}).get("previous_report_at")
    if stamped:
        parsed = parse_datetime(stamped)
        if parsed is not None:
            return parsed
    return event.created_at
