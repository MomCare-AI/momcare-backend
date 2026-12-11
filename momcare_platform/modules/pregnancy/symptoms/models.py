"""Symptom / danger-sign reports from the patient app (Phase 8, MC-026).

A report is what she said and when: the danger signs she ticked (codes from
``catalogue.DANGER_SIGNS``), an optional note in her own words, and a snapshot
of her latest reading at that moment so a clinician reading the report later
sees what her vitals were when she felt this way -- not what they are now.

D19: a report never changes the risk level. A danger sign raises its own
``source="symptom"`` alert (``alert``), which only a clinician closes.

Tenancy: ``organization`` (copied from the patient) is the RLS path and the
scoping lookup. Never edited, never deleted.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import UUIDPrimaryKeyModel
from momcare_platform.modules.pregnancy.symptoms.catalogue import SEVERITY_CHOICES, SEVERITY_NONE


class SymptomReport(UUIDPrimaryKeyModel):
    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, related_name="symptom_reports"
    )
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="symptom_reports")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="symptom_reports")
    signs = models.JSONField(default=list, blank=True)
    note = models.TextField(blank=True)
    severity = models.CharField(max_length=10, choices=SEVERITY_CHOICES, default=SEVERITY_NONE, db_index=True)
    # {"reading_id", "recorded_at", values..., "final_risk_level"} or null when
    # she had no reading yet -- never a made-up normal value.
    vitals_snapshot = models.JSONField(null=True, blank=True)
    alert = models.ForeignKey(
        "alerts.Alert", on_delete=models.PROTECT, null=True, blank=True, related_name="symptom_reports"
    )
    reported_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reported_at = models.DateTimeField(auto_now_add=True, db_index=True)
    # Her app's id for this report (optional, core/common/sync.py rule): an
    # offline retry answers the stored report instead of filing it twice.
    client_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["-reported_at"]
        indexes = [
            models.Index(fields=["organization", "-reported_at"]),
            models.Index(fields=["pregnancy", "-reported_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["pregnancy", "client_id"],
                condition=models.Q(client_id__isnull=False),
                name="one_symptom_report_per_client_id",
            ),
        ]

    def __str__(self) -> str:
        return f"Symptom report {self.pk} ({self.severity})"
