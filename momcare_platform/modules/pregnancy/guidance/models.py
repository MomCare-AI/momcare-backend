"""Doctor-to-patient instructions and weekly pregnancy tips (Phase 8).

``PatientInstruction`` (MC-033/035) is one-way: care advice, a medicine
reminder or a diet note from her care team. **There are no replies** -- the
same decision as care-plan notes: nobody watches a reply channel, and anything
urgent must go through readings, symptom reports and alerts. A withdrawn
instruction is deactivated, never deleted, so the history stays whole.
Tenancy: ``organization`` (from the patient), RLS like every tenant table.

``PregnancyTip`` (MC-036/011) is platform content, the same for every
hospital: short, sourced tips for a range of gestational weeks in English and
Urdu. Not tenant data, so no RLS (like the geo reference tables); seeded by a
data migration, editable only in Django admin.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import Deactivatable, TimeStampedModel, UUIDPrimaryKeyModel


class PatientInstruction(UUIDPrimaryKeyModel, Deactivatable, TimeStampedModel):
    CATEGORY_CARE_ADVICE = "care_advice"
    CATEGORY_MEDICINE_REMINDER = "medicine_reminder"
    CATEGORY_DIET_NOTE = "diet_note"
    CATEGORY_OTHER = "other"
    CATEGORY_CHOICES = [
        (CATEGORY_CARE_ADVICE, "Care advice"),
        (CATEGORY_MEDICINE_REMINDER, "Medicine reminder"),
        (CATEGORY_DIET_NOTE, "Diet note"),
        (CATEGORY_OTHER, "Other"),
    ]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="instructions")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="instructions")
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    text = models.TextField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    # When she first opened it in the app.
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["pregnancy", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.get_category_display()} for {self.patient_id}"


class PregnancyTip(UUIDPrimaryKeyModel, TimeStampedModel):
    week_from = models.PositiveSmallIntegerField()
    week_to = models.PositiveSmallIntegerField()
    title_en = models.CharField(max_length=120)
    title_ur = models.CharField(max_length=120)
    body_en = models.TextField()
    body_ur = models.TextField()
    source_name = models.CharField(max_length=200)
    source_url = models.URLField(max_length=300)
    order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["week_from", "order"]
        constraints = [
            models.CheckConstraint(condition=models.Q(week_to__gte=models.F("week_from")), name="tip_week_range"),
        ]

    def __str__(self) -> str:
        return f"Weeks {self.week_from}-{self.week_to}: {self.title_en}"


class WeeklyContent(UUIDPrimaryKeyModel, TimeStampedModel):
    """Phase 20 (design P5): her week's pregnancy (or postnatal) content -- one
    entry per gestational week 4-42 and per postnatal week 1-6, in English and
    Urdu, with its source, and an optional Urdu recording.

    Platform content like ``PregnancyTip`` (no RLS, not tenant data): this table
    is the **code default** (seeded from ``weekly_seed.py``); the content
    console overrides an entry through a published ``ContentVersion`` of kind
    ``weekly_content`` (key ``pregnancy-24`` / ``postnatal-2``), approved first.
    Never deleted (``is_active`` hides one)."""

    STAGE_PREGNANCY = "pregnancy"
    STAGE_POSTNATAL = "postnatal"
    STAGE_CHOICES = [(STAGE_PREGNANCY, "Pregnancy week"), (STAGE_POSTNATAL, "Postnatal week")]
    WEEKS = {STAGE_PREGNANCY: (4, 42), STAGE_POSTNATAL: (1, 6)}

    stage = models.CharField(max_length=10, choices=STAGE_CHOICES)
    week = models.PositiveSmallIntegerField()
    title_en = models.CharField(max_length=120)
    title_ur = models.CharField(max_length=120)
    body_en = models.TextField()
    body_ur = models.TextField()
    source_name = models.CharField(max_length=200)
    source_url = models.URLField(max_length=300)
    # The Urdu recording (``MediaAsset`` category ``content_audio``), if any.
    audio_ur = models.ForeignKey("media.MediaAsset", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["stage", "week"]
        constraints = [
            models.UniqueConstraint(fields=["stage", "week"], name="weekly_content_one_per_week"),
            models.CheckConstraint(
                condition=(models.Q(stage="pregnancy", week__gte=4, week__lte=42))
                | (models.Q(stage="postnatal", week__gte=1, week__lte=6)),
                name="weekly_content_week_range",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.key}: {self.title_en}"

    @property
    def key(self) -> str:
        return f"{self.stage}-{self.week}"
