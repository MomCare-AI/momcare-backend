"""Checks on a lab report once OCR has read it (10 Dec 2026).

A report is uploaded from her app or by hospital staff; the photo itself was
already checked at upload (``core/media/quality.py``: too small, dark, blank or
blurry is refused before anything is stored). When OCR finishes, before any
clinician looks at the form, ``apply_checks`` decides whether the report can be
used at all:

- ``unreadable`` -- the photo could not be opened or no text was found on it;
- ``name_mismatch`` -- the patient name printed on the report was read with
  confidence (``MOMCARE_REPORT_NAME_CHECK_MIN_CONFIDENCE``) and shares no word
  with hers: it is someone else's report;
- ``no_results`` -- text was read but no test result in it.

Any of these closes the review (status ``rejected``, ``reviewed_by`` NULL,
``auto_check`` = the code, ``reject_reason`` = what to do) and asks whoever
uploaded it for a new one: her app's notification, or the staff member's. **No
value from it is stored** -- the Verify rule is untouched, a check can only
refuse, never accept. A report that passes is left for the clinician exactly as
before; the care team is told about her upload only then, so they are never
sent to a report that has already been sent back.

Kept to what a machine can say safely:

- a name is compared word by word, and a word matches when it is the same, or
  when both are 4+ letters and nearly the same (``difflib`` ratio >= 0.8, so an
  OCR slip such as "Fatma" for "Fatima" still matches); titles and kinship words
  (Mrs, Bibi, Begum, W/O...) are not names. One shared word is enough: a married
  name ("Fatima Bilal" for "Fatima Noor") still passes. A name read with low
  confidence, or not found, is never a refusal: the clinician's form says so
  (``name_check``);
- a failure that is not the photo's fault (the OCR service down, an engine
  error, a deleted document) never closes the review: the clinician can still
  fill in the form by hand, as before.

Idempotent: ``checked_at`` is set once, under a row lock; a second call (the
worker's signal and the request both, or a redelivered job) changes nothing.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from momcare_platform.core.media import services as media_services
from momcare_platform.core.media.models import DocumentExtraction
from momcare_platform.core.notifications import recipients
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.labs.models import LabReview

# OCR error codes that mean the photo itself could not be read. Anything else
# (ocr_unavailable, ocr_error, document_deleted) is ours, not hers.
UNREADABLE_CODES = frozenset({"unreadable", "no_text"})

# Not part of a person's name for this comparison.
NOT_A_NAME = frozenset(
    {
        "mrs",
        "mr",
        "ms",
        "miss",
        "madam",
        "dr",
        "bibi",
        "begum",
        "sahiba",
        "patient",
        "name",
        "wife",
        "daughter",
        "of",
        "wo",
        "do",
        "so",
        "w",
        "d",
        "s",
        "o",
    }
)

# What the person who uploaded it reads (her app, or the staff member's screen).
REASONS = {
    LabReview.CHECK_UNREADABLE: (
        "We could not read this report. Take a clear photo of the whole page in good light and upload it again."
    ),
    LabReview.CHECK_NO_RESULTS: (
        "This does not look like a lab report: we could not find any test results on it. Upload a clear "
        "photo of the lab report page that shows the results."
    ),
    LabReview.CHECK_NAME_MISMATCH: (
        "The name on this report ({name}) is not your name. Please upload your own report."
    ),
}
# The same refusal, worded for the staff member who uploaded it for her.
STAFF_NAME_MISMATCH = (
    "The name on this report ({name}) does not match {patient}. Upload a report that belongs to {patient}."
)

NAME_MATCH = "match"
NAME_MISMATCH = "mismatch"
NAME_UNCLEAR = "unclear"
NAME_NOT_FOUND = "not_found"


def name_words(text: str) -> list[str]:
    words = re.sub(r"[^a-z\s]", " ", (text or "").lower().replace("/", "")).split()
    return [w for w in words if len(w) >= 2 and w not in NOT_A_NAME]


def _same_word(a: str, b: str) -> bool:
    if a == b:
        return True
    return min(len(a), len(b)) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.8


def names_share_a_word(one: str, other: str) -> bool | None:
    """True/False, or None when either side has no usable word to compare."""
    a, b = name_words(one), name_words(other)
    if not a or not b:
        return None
    return any(_same_word(x, y) for x in a for y in b)


def _name_field(review: LabReview) -> dict | None:
    """The patient name OCR read (the extraction's, never a clinician's edit)."""
    extraction = review.extraction
    if extraction is None or extraction.status != DocumentExtraction.STATUS_READY:
        return None
    found = (extraction.fields or {}).get("patient_name")
    if not isinstance(found, dict) or not str(found.get("value") or "").strip():
        return None
    return found


def name_check(review: LabReview) -> dict:
    """For the clinician's form: does the name on the report look like hers?"""
    found = _name_field(review)
    if found is None:
        return {"status": NAME_NOT_FOUND, "name_on_report": None}
    shared = names_share_a_word(review.patient.full_name, str(found["value"]))
    confident = float(found.get("confidence") or 0) >= settings.MOMCARE_REPORT_NAME_CHECK_MIN_CONFIDENCE
    if shared is None:
        status = NAME_UNCLEAR
    elif shared:
        status = NAME_MATCH
    else:
        status = NAME_MISMATCH if confident else NAME_UNCLEAR
    return {"status": status, "name_on_report": str(found["value"])}


def evaluate(review: LabReview) -> str | None:
    """The ``auto_check`` code that sends this report back, or None (it goes on)."""
    extraction = review.extraction
    if extraction is None or not extraction.is_finished:
        return None
    if extraction.status == DocumentExtraction.STATUS_FAILED:
        return LabReview.CHECK_UNREADABLE if extraction.error_code in UNREADABLE_CODES else None
    if extraction.error_code in UNREADABLE_CODES:
        return LabReview.CHECK_UNREADABLE
    if name_check(review)["status"] == NAME_MISMATCH:
        return LabReview.CHECK_NAME_MISMATCH
    if not (extraction.fields or {}).get("results"):
        return LabReview.CHECK_NO_RESULTS
    return None


def _reason(review: LabReview, code: str) -> str:
    if code != LabReview.CHECK_NAME_MISMATCH:
        return REASONS[code]
    name = name_check(review)["name_on_report"]
    if review.source == LabReview.SOURCE_PATIENT_APP:
        return REASONS[code].format(name=name)
    return STAFF_NAME_MISMATCH.format(name=name, patient=review.patient.full_name)


def apply_checks(review: LabReview) -> LabReview:
    """Run the checks once OCR has finished; close the review if it cannot be used."""
    with transaction.atomic():
        review = (
            LabReview.objects.select_for_update(of=("self",))
            .select_related("patient", "extraction", "pregnancy", "uploaded_by")
            .get(pk=review.pk)
        )
        extraction = review.extraction
        if (
            review.checked_at is not None
            or review.status != LabReview.STATUS_PENDING
            or extraction is None
            or not extraction.is_finished
        ):
            return review
        # A clinician already typing it by hand (a saved draft) is never
        # overruled by OCR finishing late on the worker (review batch 48): the
        # draft was lost and she was asked to upload again.
        code = None if review.edited_at is not None else evaluate(review)
        now = timezone.now()
        review.checked_at = now
        if code is None:
            review.save(update_fields=["checked_at", "updated_at"])
            _report_ready(review)
            return review
        review.status = LabReview.STATUS_REJECTED
        review.auto_check = code
        review.reject_reason = _reason(review, code)[:500]
        review.reviewed_by = None
        review.reviewed_at = now
        review.save(
            update_fields=[
                "checked_at",
                "status",
                "auto_check",
                "reject_reason",
                "reviewed_by",
                "reviewed_at",
                "updated_at",
            ]
        )
        if code == LabReview.CHECK_NAME_MISMATCH and review.source != LabReview.SOURCE_PATIENT_APP:
            # Review batch 41: staff filed another woman's report under her. It
            # stayed attached to her record, so it showed in HER documents and
            # her data export and she could open it (and the staff wording
            # names the other woman). The file and what OCR read from it go
            # now; the closed review keeps the reason for the uploader.
            media_services.soft_delete(review.document, remove_now=True)
        _ask_for_new_upload(review)
        return review


def _report_ready(review: LabReview) -> None:
    """Her upload passed: now her care team (else the hospital admins) hear of it."""
    if review.source != LabReview.SOURCE_PATIENT_APP:
        return
    patient = review.patient
    notify(
        recipients.care_team(review.pregnancy)
        if review.pregnancy is not None
        else recipients.hospital_admins(patient.organization_id),
        notification_type=Notification.TYPE_LAB_REVIEW_PENDING,
        text=f"{patient.full_name} uploaded a lab report to review.",
        target_kind=Notification.TARGET_LAB_REVIEW,
        target_id=review.pk,
    )


def _ask_for_new_upload(review: LabReview) -> None:
    if review.source == LabReview.SOURCE_PATIENT_APP:
        people = recipients.patient_user(review.patient)
        text = review.reject_reason
    else:
        people = [review.uploaded_by] if review.uploaded_by_id else []
        text = f"Lab report for {review.patient.full_name} not accepted: {review.reject_reason}"
    notify(
        people,
        notification_type=Notification.TYPE_LAB_REVIEW_REJECTED,
        text=text[:255],
        target_kind=Notification.TARGET_LAB_REVIEW,
        target_id=review.pk,
    )


def on_extraction_finished(sender, extraction, **kwargs) -> None:
    """``core.media.signals.extraction_finished``: the OCR worker finished a
    lab report. (When OCR ran inside the upload request the review did not
    exist yet; ``services.open_review`` runs the checks itself.)"""
    if extraction.purpose != DocumentExtraction.PURPOSE_LAB_REPORT:
        return
    for review in LabReview.objects.filter(extraction=extraction, checked_at__isnull=True):
        apply_checks(review)
