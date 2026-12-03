"""What a clinician did about a clinical reminder (Phase 17, design C5).

Append-only: the latest row per (pregnancy, code) is the reminder's current
state, older rows are its history. A correction is a new row. The database
refuses an UPDATE of anything but ``organization_id`` (the one change a
patient transfer makes, moving her record) and every DELETE
(``reminders.0002``).

Tenancy: ``organization`` is copied from her patient when the row is written
(Phase 8 style), RLS on it; moved with her record on a transfer
(``transfers.services._DENORMALISED``).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import UUIDPrimaryKeyModel
from momcare_platform.modules.pregnancy.reminders import catalogue


class ClinicalReminderAction(UUIDPrimaryKeyModel):
    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="reminder_actions")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="reminder_actions")
    code = models.CharField(max_length=30, choices=catalogue.CODE_CHOICES)
    action = models.CharField(max_length=20, choices=catalogue.ACTION_CHOICES)
    # When it was done (a dose given, a screen taken, counselling given).
    done_on = models.DateField(null=True, blank=True)
    # A deferral re-opens the reminder on this day.
    deferred_until = models.DateField(null=True, blank=True)
    # Tetanus only: which dose of the series, and the next dose's date as the
    # clinician entered it (never computed here).
    dose_number = models.PositiveSmallIntegerField(null=True, blank=True)
    next_due_on = models.DateField(null=True, blank=True)
    # GDM screen only: the verified lab result the clinician named as evidence.
    lab_result = models.ForeignKey("labs.LabResult", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    note = models.TextField(blank=True)
    # NOT NULL author: prefetched, never joined (Phase 11 rule -- after a
    # transfer the receiving hospital cannot read the sender's staff).
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["pregnancy", "code", "-created_at"], name="reminder_action_latest")]
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(action="deferred") & models.Q(deferred_until__isnull=False))
                | (~models.Q(action="deferred") & models.Q(deferred_until__isnull=True)),
                name="reminder_deferred_has_date",
            ),
            models.CheckConstraint(
                condition=models.Q(done_on__isnull=True) | models.Q(action="done"),
                name="reminder_done_on_only_when_done",
            ),
            models.CheckConstraint(
                condition=models.Q(dose_number__isnull=True, next_due_on__isnull=True)
                | models.Q(code="td_vaccination", action="done"),
                name="reminder_dose_only_for_td_done",
            ),
            models.CheckConstraint(
                condition=models.Q(dose_number__isnull=True)
                | models.Q(dose_number__gte=1, dose_number__lte=catalogue.MAX_DOSE_NUMBER),
                name="reminder_dose_number_1_to_5",
            ),
            models.CheckConstraint(
                condition=models.Q(lab_result__isnull=True) | models.Q(code="gdm_screen"),
                name="reminder_lab_result_only_for_gdm",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.code}: {self.action} ({self.pregnancy_id})"
