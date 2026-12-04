"""Bulk onboarding by CSV (Phase 23, design A7).

One ``ImportJob`` per uploaded file: a hospital administrator's list of staff
to invite or patients to register. The upload is **always a dry run first**
(validation and uniqueness probes only -- no service is called, no email is
sent, no AI summary is asked for); ``run`` then onboards the same stored file
(its SHA-256 checked again) through the very services the single endpoints use
(``onboard_staff`` + the invitation email, the ``POST /api/patients/``
serializer + ``onboard_patient``), so every validation rule applies.

The report keeps a row number, a status and the field errors -- **never a value
from the file** (the file holds names, phone numbers and national ids; the
report outlives it). The file itself is a private ``MediaAsset(category=
bulk_import)`` that expires 24 hours after the upload like any unattached
upload.

Tenancy: ``organization`` (RLS fail-closed, ``bulk_import.0001``).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel


class ImportJob(UUIDPrimaryKeyModel, TimeStampedModel):
    KIND_STAFF = "staff"
    KIND_PATIENTS = "patients"
    KIND_CHOICES = [(KIND_STAFF, "Staff invitations"), (KIND_PATIENTS, "Patients")]

    # validated: the dry run found every row fine (run is allowed);
    # invalid: the dry run found errors (fix the file and upload it again);
    # completed / completed_with_errors: the run (a row can still fail at the
    # run -- something changed since the dry run -- and is reported).
    STATUS_VALIDATED = "validated"
    STATUS_INVALID = "invalid"
    STATUS_COMPLETED = "completed"
    STATUS_COMPLETED_WITH_ERRORS = "completed_with_errors"
    STATUS_CHOICES = [
        (STATUS_VALIDATED, "Checked: ready to run"),
        (STATUS_INVALID, "Checked: has errors"),
        (STATUS_COMPLETED, "Imported"),
        (STATUS_COMPLETED_WITH_ERRORS, "Imported with errors"),
    ]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    status = models.CharField(max_length=25, choices=STATUS_CHOICES, db_index=True)
    file = models.ForeignKey("media.MediaAsset", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    file_sha256 = models.CharField(max_length=64)
    original_filename = models.CharField(max_length=120, blank=True)
    row_count = models.PositiveIntegerField(default=0)
    valid_count = models.PositiveIntegerField(default=0)
    error_count = models.PositiveIntegerField(default=0)
    created_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    # {"file_errors": [...], "rows": [{"row": 2, "status": ..., "errors": {field: [message]}, ...}]}
    report = models.JSONField(default=dict, blank=True)
    ran_at = models.DateTimeField(null=True, blank=True)
    ran_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.kind} import {self.pk} ({self.status})"

    @property
    def has_run(self) -> bool:
        return self.ran_at is not None
