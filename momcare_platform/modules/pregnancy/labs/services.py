"""Lab review workflow (Phase 6).

``open_review`` -- a lab report arrived (her app or staff): store-side work is
already done by ``core.media``; this starts the OCR job and opens the review.
When OCR has finished, ``checks.apply_checks`` sends back a report that cannot
be used (unreadable, no results, someone else's name) before anyone reviews it.

``verify`` -- the clinician's Verify: ``LabResult`` rows, and for hemoglobin
and glucose one ``VitalReading(source=lab_report, recorded_at=collection
date)``. Saving that reading fires the normal ``post_save`` scoring (Phase 3:
one RiskAssessment for the reading just saved, alerts synced in the same
transaction), and every later reading carries the new hemoglobin/glucose
forward (D7/D20) -- nothing here re-implements scoring.

``reject`` -- closes the review with a reason she can read.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common.validators import VITAL_LIMITS
from momcare_platform.core.media import services as media_services
from momcare_platform.core.media.models import DocumentExtraction, MediaAsset
from momcare_platform.core.media.ocr.parsers import ANALYTES_BY_CODE, convert, num_str, unit_key
from momcare_platform.core.notifications import recipients
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.alerts.services import is_superseded_report_reading
from momcare_platform.modules.pregnancy.labs import checks
from momcare_platform.modules.pregnancy.labs.models import LabResult, LabReview
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

# Hemoglobin and glucose are the risk model's lab inputs (D20); the vital signs a report
# prints (9 Dec 2026) go into the same one reading; the other tests are stored and
# trended only.
READING_FIELD = {
    "hemoglobin": "hemoglobin",
    "fasting_glucose": "blood_glucose",
    "random_glucose": "blood_glucose",
    "glucose": "blood_glucose",
    "systolic_bp": "systolic_bp",
    "diastolic_bp": "diastolic_bp",
    "heart_rate": "heart_rate",
    "respiratory_rate": "respiratory_rate",
    "temperature": "body_temp_f",
    "spo2": "spo2",
}
# When a report has more than one glucose, the reading takes the fasting one:
# its timing is known, and the safety net's fasting bands are the stricter.
GLUCOSE_PREFERENCE = ("fasting_glucose", "random_glucose", "glucose")
READING_ORDER = (
    "hemoglobin",
    *GLUCOSE_PREFERENCE,
    "systolic_bp",
    "diastolic_bp",
    "heart_rate",
    "respiratory_rate",
    "temperature",
    "spo2",
)
# Plausibility for the analytes that have no VITAL_LIMITS entry: only stops a
# typo (a value of zero, or six digits), not a clinical judgement.
GENERIC_MAX = Decimal("100000")
# A report collected longer ago than this is not "the latest test" for anything.
MAX_REPORT_AGE = timedelta(days=366)


class LabReviewError(Exception):
    """A business-rule refusal (409); ``errors`` are field errors (400)."""

    def __init__(self, message: str = "", errors: dict | None = None):
        super().__init__(message)
        self.errors = errors or {}


def open_review(*, asset: MediaAsset, patient, pregnancy, source: str, uploaded_by) -> LabReview:
    extraction = media_services.start_extraction(
        asset, purpose=DocumentExtraction.PURPOSE_LAB_REPORT, requested_by=uploaded_by
    )
    review = LabReview.objects.create(
        organization=patient.organization,
        patient=patient,
        pregnancy=pregnancy,
        document=asset,
        extraction=extraction,
        source=source,
        uploaded_by=uploaded_by,
    )
    if extraction.is_finished:
        # OCR ran inside this request (no broker): check it now. On a worker the
        # extraction_finished signal does it (labs/checks.py). Either way her care
        # team hears of her upload only once it has passed the checks.
        review = checks.apply_checks(review)
    return review


def _tell_her(review: LabReview, notification_type: str, text: str) -> None:
    """Phase 7: the decision on a report reaches her app (if she has one)."""
    notify(
        recipients.patient_user(review.patient),
        notification_type=notification_type,
        text=text,
        target_kind=Notification.TARGET_LAB_REVIEW,
        target_id=review.pk,
    )


def current_fields(review: LabReview) -> dict:
    """What the review form shows: the clinician's saved copy, else what OCR read."""
    if review.fields is not None:
        return review.fields
    extraction = review.extraction
    if extraction is not None and extraction.status == DocumentExtraction.STATUS_READY:
        return extraction.fields or {"results": []}
    return {"results": []}


def _decimal(value, label: str, errors: dict, key: str) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation, ValueError:
        errors[key] = f"{label} must be a number."
        return None
    if not number.is_finite():
        errors[key] = f"{label} must be a number."
        return None
    if abs(number) >= Decimal("1e9"):
        # quantize() of a 30-digit value raised InvalidOperation (a 500 on
        # Verify); no laboratory value is near this, the range check follows.
        errors[key] = f"{label} is out of range."
        return None
    return number


def clean_results(results: list) -> tuple[list[dict], dict]:
    """The clinician's results -> rows in platform units, or field errors.

    Each item: ``analyte`` (a dictionary code), ``value``, optional ``unit``
    (any unit the analyte's table converts; default the platform unit),
    ``reference_low``/``reference_high``/``reference_text`` (the report's
    printed range, in the same unit as ``value``), ``original_value``/
    ``original_unit`` (kept as printed)."""
    errors: dict = {}
    clean: list[dict] = []
    if not isinstance(results, list) or not results:
        return [], {"results": "Add at least one result."}
    seen: set[str] = set()
    for index, item in enumerate(results):
        prefix = f"results[{index}]"
        if not isinstance(item, dict):
            errors[prefix] = "Each result is an object."
            continue
        code = item.get("analyte")
        if not isinstance(code, str) or code not in ANALYTES_BY_CODE:
            errors[f"{prefix}.analyte"] = f"Unknown analyte. Known: {', '.join(sorted(ANALYTES_BY_CODE))}."
            continue
        analyte = ANALYTES_BY_CODE[code]
        if code in seen:
            errors[f"{prefix}.analyte"] = "Each analyte once per report."
            continue
        seen.add(code)
        raw = _decimal(item.get("value"), "Value", errors, f"{prefix}.value")
        if raw is None:
            errors.setdefault(f"{prefix}.value", "A value is required.")
            continue
        unit = item.get("unit") or ""
        if not isinstance(unit, str):  # a number or a list as the unit was a 500
            errors[f"{prefix}.unit"] = "Write the unit as text."
            continue
        unit = unit.strip()
        if unit and unit_key(unit) == unit_key(analyte.unit):
            unit = ""
        converted = convert(analyte, raw, unit or analyte.unit)
        if converted is None:
            errors[f"{prefix}.unit"] = f"{unit!r} is not a unit for {analyte.label}."
            continue
        value = converted[0]
        limits = VITAL_LIMITS.get(READING_FIELD.get(code, ""), None)
        low, high = (limits[0], limits[1]) if limits else (Decimal("0"), GENERIC_MAX)
        if not (low <= value <= high) or value <= 0:
            errors[f"{prefix}.value"] = (
                f"{analyte.label} must be between {num_str(low)} and {num_str(high)} {analyte.unit} to be recorded."
                if limits
                else f"{analyte.label} must be a positive number."
            )
            continue
        refs = {}
        for key in ("reference_low", "reference_high"):
            number = _decimal(item.get(key), key.replace("_", " ").capitalize(), errors, f"{prefix}.{key}")
            if number is not None and not (0 <= number <= GENERIC_MAX):
                # The column holds 10 digits: 1e9 overflowed it, a 500 after the
                # reading, its assessment and its alert had been written.
                errors[f"{prefix}.{key}"] = f"A reference value is between 0 and {num_str(GENERIC_MAX)}."
                continue
            if number is not None:
                conv = convert(analyte, number, unit or analyte.unit)
                refs[key] = conv[0] if conv else None
        clean.append(
            {
                "analyte": code,
                "value": value,
                "unit": analyte.unit,
                "original_value": str(item.get("original_value") or raw)[:30],
                "original_unit": str(item.get("original_unit") or unit or analyte.unit)[:30],
                "reference_low": refs.get("reference_low"),
                "reference_high": refs.get("reference_high"),
                "reference_text": str(item.get("reference_text") or "")[:60],
                "glucose_context": analyte.glucose_context,
            }
        )
    return clean, errors


def _clinic_today(organization) -> date:
    return timezone.localtime(timezone.now(), ZoneInfo(str(organization.timezone))).date()


def check_collected_on(value, organization) -> tuple[date | None, str]:
    if value in (None, ""):
        return None, "The date the sample was collected is required."
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            return None, "Use YYYY-MM-DD."
    today = _clinic_today(organization)
    if value > today:
        return None, "The collection date cannot be in the future."
    if today - value > MAX_REPORT_AGE:
        return None, "This report is over a year old; it cannot stand as her latest result."
    return value, ""


def pregnancy_start(pregnancy) -> date | None:
    if pregnancy.lmp:
        return pregnancy.lmp
    if pregnancy.edd:
        return pregnancy.edd - timedelta(days=280)
    return None


def _recorded_at(collected_on: date, organization) -> datetime:
    """The collection date as a moment: 09:00 in the clinic's time zone (labs
    print a date, rarely a time), never later than now."""
    moment = datetime.combine(collected_on, time(9, 0), tzinfo=ZoneInfo(str(organization.timezone)))
    return min(moment, timezone.now())


def _reading_value(reading_values: dict, field: str):
    row = reading_values.get(field)
    return row["value"] if row else None


def _blood_pressure_errors(clean: list[dict]) -> dict:
    """The same rule as the manual reading: both numbers or neither, systolic above
    diastolic. A report that printed only one is corrected by the clinician, not guessed."""
    systolic = next((r["value"] for r in clean if r["analyte"] == "systolic_bp"), None)
    diastolic = next((r["value"] for r in clean if r["analyte"] == "diastolic_bp"), None)
    if (systolic is None) != (diastolic is None):
        return {"results": "Blood pressure needs both the systolic and the diastolic number."}
    if systolic is not None and systolic <= diastolic:
        return {"results": "Systolic pressure must be higher than diastolic."}
    return {}


@transaction.atomic
def verify(review: LabReview, *, results: list, collected_on, by) -> dict:
    review = (
        LabReview.objects.select_for_update(of=("self",))
        .select_related("pregnancy", "patient", "organization")
        .get(pk=review.pk)
    )
    if review.status != LabReview.STATUS_PENDING:
        raise LabReviewError(f"This review is already {review.status}.")
    clean, errors = clean_results(results)
    errors.update(_blood_pressure_errors(clean))
    collected, date_error = check_collected_on(collected_on, review.organization)
    if date_error:
        errors["collected_on"] = date_error
    if errors or collected is None:
        raise LabReviewError(errors=errors)
    now = timezone.now()

    reading = None
    reading_note = ""
    pregnancy = review.pregnancy
    reading_values: dict = {}
    for code in READING_ORDER:
        row = next((r for r in clean if r["analyte"] == code), None)
        if row is None:
            continue
        field = READING_FIELD[code]
        if field in reading_values:
            continue
        reading_values[field] = row
    if reading_values:
        start = pregnancy_start(pregnancy) if pregnancy is not None else None
        if pregnancy is None or pregnancy.status != pregnancy.STATUS_ACTIVE:
            reading_note = "No active pregnancy: stored as lab results only, not as a reading."
        elif start is not None and collected < start:
            reading_note = "Collected before this pregnancy began: stored as lab results only."
        else:
            glucose = reading_values.get("blood_glucose")
            reading = VitalReading.objects.create(
                pregnancy=pregnancy,
                hemoglobin=reading_values["hemoglobin"]["value"] if "hemoglobin" in reading_values else None,
                blood_glucose=glucose["value"] if glucose else None,
                glucose_context=(glucose["glucose_context"] or "unknown") if glucose else "",
                systolic_bp=_reading_value(reading_values, "systolic_bp"),
                diastolic_bp=_reading_value(reading_values, "diastolic_bp"),
                heart_rate=_reading_value(reading_values, "heart_rate"),
                respiratory_rate=_reading_value(reading_values, "respiratory_rate"),
                body_temp_f=_reading_value(reading_values, "body_temp_f"),
                spo2=_reading_value(reading_values, "spo2"),
                source=VitalReading.SOURCE_LAB_REPORT,
                recorded_at=_recorded_at(collected, review.organization),
                recorded_by=by,
            )

    if reading is not None and is_superseded_report_reading(reading):
        reading_note = "She has a newer reading: this report is kept on her record and scored, but raises no alert."

    created = []
    for row in clean:
        links_reading = reading is not None and any(row is chosen for chosen in reading_values.values())
        created.append(
            LabResult.objects.create(
                organization=review.organization,
                patient=review.patient,
                pregnancy=pregnancy,
                lab_review=review,
                source_document=review.document,
                analyte=row["analyte"],
                value=row["value"],
                unit=row["unit"],
                original_value=row["original_value"],
                original_unit=row["original_unit"],
                reference_low=row["reference_low"],
                reference_high=row["reference_high"],
                reference_text=row["reference_text"],
                collected_on=collected,
                glucose_context=row["glucose_context"],
                verified_by=by,
                verified_at=now,
                vital_reading=reading if links_reading else None,
            )
        )
    review.fields = {
        "collected_on": collected.isoformat(),
        "results": [
            {
                **{k: v for k, v in row.items() if k not in ("value", "reference_low", "reference_high")},
                "value": num_str(row["value"]),
                "reference_low": num_str(row["reference_low"]) if row["reference_low"] is not None else None,
                "reference_high": num_str(row["reference_high"]) if row["reference_high"] is not None else None,
            }
            for row in clean
        ],
    }
    review.status = LabReview.STATUS_VERIFIED
    review.reviewed_by = by
    review.reviewed_at = now
    review.save(update_fields=["fields", "status", "reviewed_by", "reviewed_at", "updated_at"])
    _tell_her(review, Notification.TYPE_LAB_REVIEW_VERIFIED, "Your care team has checked your lab report.")
    return {"review": review, "results": created, "reading": reading, "reading_note": reading_note}


@transaction.atomic
def reject(review: LabReview, *, reason: str, by, wrong_patient: bool = False) -> LabReview:
    review = LabReview.objects.select_for_update().get(pk=review.pk)
    if review.status != LabReview.STATUS_PENDING:
        raise LabReviewError(f"This review is already {review.status}.")
    review.status = LabReview.STATUS_REJECTED
    review.reject_reason = reason
    review.reviewed_by = by
    review.reviewed_at = timezone.now()
    review.save(update_fields=["status", "reject_reason", "reviewed_by", "reviewed_at", "updated_at"])
    if review.source == LabReview.SOURCE_PATIENT_APP:
        _tell_her(
            review,
            Notification.TYPE_LAB_REVIEW_REJECTED,
            f"Your lab report could not be accepted: {reason}"[:255],
        )
        return review
    # A report staff filed (review batch 48): she never sent it, so the
    # decision goes to its uploader, never to her (the reason may name
    # another woman; her app offered "Upload again" for a report she never
    # sent). Filed under the wrong woman: the file goes, as the automatic name
    # check does it (batch 41), else it stayed in HER documents and export.
    if wrong_patient and review.document_id is not None:
        media_services.soft_delete(review.document, remove_now=True)
    if review.uploaded_by_id and review.uploaded_by_id != by.pk:
        notify(
            [review.uploaded_by],
            notification_type=Notification.TYPE_LAB_REVIEW_REJECTED,
            text=f"Lab report for {review.patient.full_name} not accepted: {reason}"[:255],
            target_kind=Notification.TARGET_LAB_REVIEW,
            target_id=review.pk,
        )
    return review


@transaction.atomic
def save_fields(review: LabReview, *, fields: dict, by) -> LabReview:
    # Re-read under a lock: a PATCH racing Verify wrote its draft fields over
    # the verified ones (the review stayed verified, its fields no longer
    # matched the LabResult rows).
    review.status = (
        LabReview.objects.select_for_update(of=("self",)).values_list("status", flat=True).get(pk=review.pk)
    )
    if review.status != LabReview.STATUS_PENDING:
        raise LabReviewError(f"This review is already {review.status}.")
    review.fields = fields
    review.edited_by = by
    review.edited_at = timezone.now()
    review.save(update_fields=["fields", "edited_by", "edited_at", "updated_at"])
    return review


def patients_needing_lab_review(queryset):
    """``?workflow=lab_review`` and the dashboard count: patients with a lab
    report waiting for a clinician."""
    return queryset.filter(lab_reviews__status=LabReview.STATUS_PENDING).distinct()
