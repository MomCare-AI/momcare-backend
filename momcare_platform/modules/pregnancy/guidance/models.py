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
