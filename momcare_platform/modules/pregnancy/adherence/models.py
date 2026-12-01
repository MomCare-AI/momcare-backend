"""Medicine adherence and exercise completion (Phase 8, MC-025/027/028).

- ``MedicationSchedule``: when a care-plan medicine (``CarePlanMedication``,
  written by a provider) is taken -- times of day in her location's zone, and
  the days it runs. One schedule per medicine row.
- ``MedicationDose``: one row per scheduled time per day, generated from the
  schedule when first needed (her "today" screen, the staff timeline, or the
  hourly adherence sweep), so a day nobody opened still exists to be missed.
  She confirms each as taken or skipped; one never confirmed by the end of its
  day is missed (derived, not stored: ``pending`` on a past day).
- ``MedicationMissedFlag``: three days in a row with a dose not taken opens a
  flag (one notification each to the care team and to her); her next
  confirmed dose clears it. Open flags are the ``?care_activity=medication_missed``
  filter on ``GET /api/patients/``.
- ``ExerciseLog``: she marks a care-plan exercise item (by its ``item_key``)
  done on a day.

Tenancy: every table carries ``organization`` (copied from the patient), the
RLS path and the scoping lookup.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import Deactivatable, TimeStampedModel, UUIDPrimaryKeyModel


class MedicationSchedule(UUIDPrimaryKeyModel, Deactivatable, TimeStampedModel):
    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="medication_schedules")
    medication = models.OneToOneField(
        "care_plans.CarePlanMedication", on_delete=models.PROTECT, related_name="schedule"
    )
    # Sorted "HH:MM" strings, her location's local time.
    times = models.JSONField(default=list)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__isnull=True) | models.Q(end_date__gte=models.F("start_date")),
                name="medication_schedule_end_after_start",
            )
        ]

    def __str__(self) -> str:
        return f"Schedule for {self.medication_id}: {', '.join(self.times)}"

    def runs_on(self, day) -> bool:
        return self.is_active and self.start_date <= day and (self.end_date is None or day <= self.end_date)


class MedicationDose(UUIDPrimaryKeyModel):
    STATUS_PENDING = "pending"
    STATUS_TAKEN = "taken"
    STATUS_SKIPPED = "skipped"
    STATUS_CHOICES = [(STATUS_PENDING, "Not confirmed"), (STATUS_TAKEN, "Taken"), (STATUS_SKIPPED, "Skipped")]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    schedule = models.ForeignKey(MedicationSchedule, on_delete=models.PROTECT, related_name="doses")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="medication_doses")
    scheduled_date = models.DateField()
    slot = models.CharField(max_length=5)  # "HH:MM"
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["scheduled_date", "slot"]
        constraints = [
            models.UniqueConstraint(fields=["schedule", "scheduled_date", "slot"], name="one_dose_per_schedule_slot")
        ]
        indexes = [models.Index(fields=["pregnancy", "scheduled_date"])]

    def __str__(self) -> str:
        return f"{self.scheduled_date} {self.slot} {self.status}"


class MedicationMissedFlag(UUIDPrimaryKeyModel):
    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    pregnancy = models.ForeignKey(
        "patients.Pregnancy", on_delete=models.PROTECT, related_name="medication_missed_flags"
    )
    first_missed_day = models.DateField()
    raised_at = models.DateTimeField(auto_now_add=True)
    cleared_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-raised_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["pregnancy"], condition=models.Q(cleared_at__isnull=True), name="one_open_missed_flag"
            )
        ]

    def __str__(self) -> str:
        return f"Missed medicines since {self.first_missed_day}"


class ExerciseLog(UUIDPrimaryKeyModel, TimeStampedModel):
    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="exercise_logs")
    care_plan = models.ForeignKey("care_plans.CarePlan", on_delete=models.PROTECT, related_name="exercise_logs")
    item_key = models.CharField(max_length=80)
    # The item's wording when she ticked it: a later plan may drop or reword it.
    label = models.CharField(max_length=300, blank=True)
    log_date = models.DateField()
    done = models.BooleanField(default=True)
    logged_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-log_date", "item_key"]
        constraints = [
            models.UniqueConstraint(fields=["pregnancy", "item_key", "log_date"], name="one_exercise_log_per_day")
        ]

    def __str__(self) -> str:
        return f"{self.item_key} on {self.log_date}: {'done' if self.done else 'not done'}"
