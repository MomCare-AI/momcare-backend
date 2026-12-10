"""Lab reviews and lab results (Phase 6, decision D9 use 3).

A ``LabReview`` is one lab report waiting for a clinician: the photo (a
``MediaAsset``), what OCR read from it (a ``DocumentExtraction``) and, once a
clinician corrects anything, their working copy of the fields. **Verify**
turns it into ``LabResult`` rows; **Reject** closes it with a reason she can
read. Nothing OCR read reaches her record without that Verify (roadmap
anti-goal).

``LabResult`` is one verified analyte value: in the platform's unit, with the
value and unit exactly as the report printed them, the report's own reference
range, the collection date, the source document and who verified it. Like a
reading it is never edited or deleted -- a correction is a new verified report.

Both are tenant data: ``organization`` (copied from the patient) is the RLS
path and the scoping lookup.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel


class LabReview(UUIDPrimaryKeyModel, TimeStampedModel):
    STATUS_PENDING = "pending"
    STATUS_VERIFIED = "verified"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Waiting for review"),
        (STATUS_VERIFIED, "Verified"),
        (STATUS_REJECTED, "Rejected"),
    ]

    SOURCE_PATIENT_APP = "patient_app"
    SOURCE_STAFF = "staff"
    SOURCE_CHOICES = [
        (SOURCE_PATIENT_APP, "Uploaded by her, in the app"),
        (SOURCE_STAFF, "Uploaded by hospital staff"),
    ]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="lab_reviews")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="lab_reviews")
    pregnancy = models.ForeignKey(
        "patients.Pregnancy", on_delete=models.PROTECT, null=True, blank=True, related_name="lab_reviews"
    )
    document = models.ForeignKey("media.MediaAsset", on_delete=models.PROTECT, related_name="lab_reviews")
    extraction = models.ForeignKey(
        "media.DocumentExtraction", on_delete=models.SET_NULL, null=True, blank=True, related_name="lab_reviews"
    )
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    # The clinician's working copy ({"collected_on": ..., "results": [...]}),
    # null until they first save a correction: until then the extraction's own
    # fields are shown, so a late-finishing OCR job still lands in the form.
    fields = models.JSONField(null=True, blank=True)
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    edited_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    # Shown to her in the app (Phase 7 adds a notification).
    reject_reason = models.CharField(max_length=500, blank=True)

    # 10 Dec 2026 (labs/checks.py): once OCR has finished, the report is checked
    # before anyone reviews it. A report that cannot be used is closed here
    # (status rejected, reviewed_by NULL, reject_reason = what to do) and whoever
    # uploaded it is asked for a new one; nothing from it is stored.
    CHECK_UNREADABLE = "unreadable"
    CHECK_NO_RESULTS = "no_results"
    CHECK_NAME_MISMATCH = "name_mismatch"
    CHECK_CHOICES = [
        (CHECK_UNREADABLE, "The photo could not be read"),
        (CHECK_NO_RESULTS, "No test results could be read"),
        (CHECK_NAME_MISMATCH, "The name on the report is someone else's"),
    ]
    auto_check = models.CharField(max_length=20, choices=CHECK_CHOICES, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "status", "-created_at"])]

    def __str__(self) -> str:
        return f"Lab review {self.pk} ({self.status})"


class LabResult(UUIDPrimaryKeyModel):
    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="lab_results")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="lab_results")
    pregnancy = models.ForeignKey(
        "patients.Pregnancy", on_delete=models.PROTECT, null=True, blank=True, related_name="lab_results"
    )
    lab_review = models.ForeignKey(LabReview, on_delete=models.PROTECT, related_name="results")
    source_document = models.ForeignKey(
        "media.MediaAsset", on_delete=models.PROTECT, null=True, blank=True, related_name="lab_results"
    )
    # A code from momcare_platform.core.media.ocr.parsers.ANALYTES.
    analyte = models.CharField(max_length=30, db_index=True)
    value = models.DecimalField(max_digits=10, decimal_places=2)
    unit = models.CharField(max_length=20)
    original_value = models.CharField(max_length=30, blank=True)
    original_unit = models.CharField(max_length=30, blank=True)
    # The report's own printed range, converted to ``unit`` -- the lab's, not ours.
    reference_low = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    reference_high = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    reference_text = models.CharField(max_length=60, blank=True)
    collected_on = models.DateField(db_index=True)
    # glucose only: fasting / random / unknown
    glucose_context = models.CharField(max_length=20, blank=True)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    verified_at = models.DateTimeField()
    # The reading Verify wrote (hemoglobin and glucose only), which re-scored risk.
    vital_reading = models.ForeignKey(
        "monitoring.VitalReading", on_delete=models.PROTECT, null=True, blank=True, related_name="lab_results"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-collected_on", "-created_at"]
        indexes = [models.Index(fields=["patient", "analyte", "-collected_on"])]

    def __str__(self) -> str:
        return f"{self.analyte} {self.value} {self.unit} on {self.collected_on}"

    @property
    def out_of_reference(self) -> bool | None:
        """Outside the report's own printed range (None when none was printed)."""
        if self.reference_low is None and self.reference_high is None:
            return None
        if self.reference_low is not None and self.value < self.reference_low:
            return True
        return self.reference_high is not None and self.value > self.reference_high
