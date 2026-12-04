"""Report exports and the clinician's daily population insight (Phase 12).

Both are tenant data with an ``organization`` column (RLS fail-closed on it,
migration 0002) and both belong to one person: an export is visible only to
whoever asked for it, an insight only to the clinician it describes. The
reports themselves (executive, ANC indicators) are computed on request and
never stored.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel


class ReportExport(UUIDPrimaryKeyModel, TimeStampedModel):
    REPORT_EXECUTIVE = "executive"
    REPORT_ANC_INDICATORS = "anc_indicators"
    REPORT_PATIENT_LIST = "patient_list"
    REPORT_ALERT_RESPONSE = "alert_response"  # Phase 17
    # Phase 23 (design A8): the hospital's access log and its consent report
    # (both hospital_admin only, like the patient list).
    REPORT_AUDIT_LOG = "audit_log"
    REPORT_CONSENT_REPORT = "consent_report"
    REPORT_CHOICES = [
        (REPORT_EXECUTIVE, "Executive report"),
        (REPORT_ANC_INDICATORS, "WHO ANC indicators"),
        (REPORT_PATIENT_LIST, "Patient list"),
        (REPORT_ALERT_RESPONSE, "Alert response times"),
        (REPORT_AUDIT_LOG, "Access audit log"),
        (REPORT_CONSENT_REPORT, "Consent report"),
    ]

    FORMAT_CSV = "csv"
    FORMAT_PDF = "pdf"
    FORMAT_CHOICES = [(FORMAT_CSV, "CSV"), (FORMAT_PDF, "PDF")]

    STATUS_QUEUED = "queued"
    STATUS_RUNNING = "running"
    STATUS_READY = "ready"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_QUEUED, "Queued"),
        (STATUS_RUNNING, "Running"),
        (STATUS_READY, "Ready"),
        (STATUS_FAILED, "Failed"),
    ]

    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, related_name="report_exports"
    )
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    report = models.CharField(max_length=20, choices=REPORT_CHOICES)
    format = models.CharField(max_length=5, choices=FORMAT_CHOICES)
    # {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD", "location": uuid|None} (+
    # "group_by" for the alert response report), as validated at the request.
    filters = models.JSONField(default=dict, blank=True)
    # The caller's reach, frozen when asked: null = the whole hospital, else
    # the branches (a location manager's own). The worker has no request to
    # work it out from, and a later change of role must not widen an export.
    location_ids = models.JSONField(null=True, blank=True)
    # The caller's display zone, so a worker cuts days and months the same
    # way the on-screen report did.
    timezone = models.CharField(max_length=64, default="UTC")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_QUEUED, db_index=True)
    error = models.CharField(max_length=255, blank=True)
    asset = models.ForeignKey("media.MediaAsset", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    row_count = models.PositiveIntegerField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "requested_by", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.report} {self.format} export {self.pk} ({self.status})"

    @property
    def is_finished(self) -> bool:
        return self.status in (self.STATUS_READY, self.STATUS_FAILED)


class PopulationInsight(UUIDPrimaryKeyModel, TimeStampedModel):
    """MC-041: one paragraph about trends across one clinician's own patients,
    at most one per clinician per day (the daily cache)."""

    STATUS_PENDING = "pending"
    STATUS_READY = "ready"
    STATUS_CHOICES = [(STATUS_PENDING, "Pending"), (STATUS_READY, "Ready")]

    SOURCE_AI = "ai"
    SOURCE_STATISTICS = "statistics"
    SOURCE_CHOICES = [(SOURCE_AI, "AI summary"), (SOURCE_STATISTICS, "Plain statistics")]

    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, related_name="population_insights"
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    day = models.DateField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    source = models.CharField(max_length=12, choices=SOURCE_CHOICES, blank=True)
    content = models.TextField(blank=True)
    # The aggregate counts the paragraph was written from -- exactly what was
    # sent to the AI provider, if anything was. Counts only, no identifiers.
    stats = models.JSONField(default=dict, blank=True)
    model_used = models.CharField(max_length=200, blank=True)
    generated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-day"]
        constraints = [models.UniqueConstraint(fields=["user", "day"], name="one_population_insight_per_day")]

    def __str__(self) -> str:
        return f"Population insight {self.user_id} {self.day}"


class PatientPrintout(UUIDPrimaryKeyModel, TimeStampedModel):
    """A printable antenatal card or discharge summary (Phase 18, design C9).

    Built by ``enqueue()`` task ``reports.build_printout`` (inline without a
    broker) into a ``MediaAsset(category=clinical_printout)`` through
    ``store_generated`` -- no patient on the asset, so it never joins her
    document list or moves with her record -- that expires after
    ``MOMCARE_PRINTOUT_HOURS`` and leaves only by the 5-minute signed link.

    Who sees one: hospital staff see their hospital's printouts; she sees only
    those she asked for herself (``requested_by``). Kept with the sender on a
    transfer (a generated file that expires within a day).
    """

    KIND_ANTENATAL_CARD = "antenatal_card"
    KIND_DISCHARGE_SUMMARY = "discharge_summary"
    KIND_CHOICES = [(KIND_ANTENATAL_CARD, "Antenatal card"), (KIND_DISCHARGE_SUMMARY, "Discharge summary")]

    STATUS_QUEUED = "queued"
    STATUS_READY = "ready"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [(STATUS_QUEUED, "Queued"), (STATUS_READY, "Ready"), (STATUS_FAILED, "Failed")]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_QUEUED, db_index=True)
    error = models.CharField(max_length=255, blank=True)
    asset = models.ForeignKey("media.MediaAsset", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "pregnancy", "-created_at"]),
            models.Index(fields=["requested_by", "-created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.pk} ({self.status})"
