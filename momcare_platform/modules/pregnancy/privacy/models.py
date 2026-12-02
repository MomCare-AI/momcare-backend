"""Data rights (Phase 13): a patient's export of her own data, and her request
to close her account.

Both rows belong to one woman (``user``) and carry the hospital she belonged
to when she asked (``organization``; NULL before enrolment). The column is the
RLS path (fail-closed policy, migration 0002): a hospital session sees only its
own patients' closure requests. Her own endpoints read under ``bypass_rls()``
with ``user=request.user`` (the ``PatientSelfView`` pattern) -- a pre-enrolment
row has no hospital for a tenant session to see.

Records are never physically deleted (CLAUDE.md). Closing an account removes
the login and minimises the identifiers on the *account*; her clinical record
(``Patient``, pregnancies, readings, alerts, plans, documents, lab results) is
retained, as the hospital's medical record.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel


class PatientDataExport(UUIDPrimaryKeyModel, TimeStampedModel):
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
    LIVE_STATUSES = (STATUS_QUEUED, STATUS_RUNNING)

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_QUEUED, db_index=True)
    error = models.CharField(max_length=255, blank=True)
    asset = models.ForeignKey("media.MediaAsset", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    # {section: number of entries} -- what the file holds, shown before download.
    section_counts = models.JSONField(default=dict, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "-created_at"])]

    def __str__(self) -> str:
        return f"Data export {self.pk} ({self.status})"

    @property
    def is_finished(self) -> bool:
        return self.status in (self.STATUS_READY, self.STATUS_FAILED)


class AccountClosureRequest(UUIDPrimaryKeyModel, TimeStampedModel):
    STATUS_PENDING = "pending"
    STATUS_COMPLETED = "completed"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_REJECTED, "Rejected"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    # Her hospital when she asked: its administrator decides. NULL (never
    # enrolled) = the platform admin decides.
    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    reason = models.CharField(max_length=500, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    # Required on a rejection: she reads it in the app.
    decision_note = models.CharField(max_length=500, blank=True)
    # What the completion did (sessions ended, fields cleared...), for the audit.
    summary = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "status", "-created_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(status="pending"),
                name="one_pending_closure_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"Account closure {self.pk} ({self.status})"
