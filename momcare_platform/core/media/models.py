"""Uploaded documents and the OCR jobs that read them (Phase 6).

``MediaAsset`` is one uploaded file: an ID card photo, a previous pregnancy
record, a lab report. Two kinds of owner, kept apart on purpose:

- **Hospital-owned** (``organization`` set): every document staff upload, and
  the lab reports an enrolled woman sends from her app. Tenant data, Postgres
  RLS on ``organization_id`` (fail-closed), scoped by the views on
  ``organization``.
- **Hers alone** (``organization`` null, ``owner`` = her account): the ID card
  she photographs to pre-fill her own profile, before or after any hospital
  knows her. Like ``PatientProfile`` it belongs to no hospital, so no hospital
  session can see it (the policy never matches a null); her own views reach it
  under ``bypass_rls()`` filtered on ``owner = request.user``.

``location`` and ``organization`` are denormalised from the patient so a scope
check never needs a join. Records are never physically deleted (CLAUDE.md):
``is_deleted`` hides one and ``cleanup_media`` removes the bytes after a grace
period; the row stays as the audit trail of what existed.

``DocumentExtraction`` is one OCR run over one asset for one form: queued →
running → ready / failed. Its ``fields`` are suggestions for a person to check;
nothing in them is ever written to a record except by that person's Save or
Verify (roadmap anti-goal).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel


def media_storage():
    """The storage behind ``MediaAsset.file`` (see ``MOMCARE_MEDIA_STORAGE``).

    A callable, so migrations record the function rather than a concrete
    backend, and the choice follows the deployment's settings."""
    from momcare_platform.core.media.storage import select_storage  # noqa: PLC0415

    return select_storage()


def media_upload_to(instance, filename: str) -> str:
    """A path with no personal data in it: the original name is kept in a
    column, never in the storage key (bucket keys end up in access logs)."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    return f"documents/{timezone.now():%Y/%m}/{instance.pk.hex}.{ext}"


class MediaAsset(UUIDPrimaryKeyModel, TimeStampedModel):
    CATEGORY_ID_DOCUMENT = "id_document"
    CATEGORY_PREGNANCY_RECORD = "pregnancy_record"
    CATEGORY_LAB_REPORT = "lab_report"
    CATEGORY_OTHER = "other"
    # Phase 9: a hospital's licence scan, the evidence a platform admin checks
    # before approving it. Hospital-owned, never on a patient record.
    CATEGORY_HOSPITAL_LICENCE = "hospital_licence"
    # Phase 10A: a document of an NGO's application (registration certificate,
    # authorisation letter...). No hospital and no owner, so only the platform
    # admin's bypass path ever reaches it.
    CATEGORY_NGO_DOCUMENT = "ngo_document"
    CATEGORY_CHOICES = [
        (CATEGORY_ID_DOCUMENT, "Identity document"),
        (CATEGORY_PREGNANCY_RECORD, "Previous pregnancy record"),
        (CATEGORY_LAB_REPORT, "Lab report"),
        (CATEGORY_OTHER, "Other document"),
        (CATEGORY_HOSPITAL_LICENCE, "Hospital licence"),
        (CATEGORY_NGO_DOCUMENT, "NGO application document"),
    ]

    # Why it was uploaded, which decides its lifecycle.
    PURPOSE_PREFILL = "prefill"  # read to fill a form; kept only if attached on Save with consent
    PURPOSE_RECORD = "record"  # stored on her record from the start
    PURPOSE_LAB_REVIEW = "lab_review"  # a lab report waiting for (or past) a clinician's review
    PURPOSE_CHOICES = [
        (PURPOSE_PREFILL, "Form pre-fill"),
        (PURPOSE_RECORD, "Patient record"),
        (PURPOSE_LAB_REVIEW, "Lab review"),
    ]

    DELETED_BY_USER = "deleted"
    DELETED_EXPIRED = "expired"
    DELETED_NO_CONSENT = "no_consent"
    DELETED_REASON_CHOICES = [
        (DELETED_BY_USER, "Deleted by a user"),
        (DELETED_EXPIRED, "Never attached; expired"),
        (DELETED_NO_CONSENT, "Saved without document-storage consent"),
    ]

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="media_assets",
    )
    location = models.ForeignKey(
        "locations.Location",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="media_assets",
    )
    patient = models.ForeignKey(
        "patients.Patient",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="documents",
    )
    # Her account, for a document she uploaded herself (her ID for her profile,
    # her lab report). Null for a document staff uploaded.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="owned_documents",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="uploaded_documents",
    )
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, db_index=True)
    purpose = models.CharField(max_length=20, choices=PURPOSE_CHOICES)
    description = models.CharField(max_length=200, blank=True)

    file = models.FileField(storage=media_storage, upload_to=media_upload_to, max_length=255)
    # Sniffed from the bytes, never taken from the client's Content-Type.
    mime_type = models.CharField(max_length=50)
    size_bytes = models.PositiveIntegerField()
    page_count = models.PositiveSmallIntegerField(default=1)
    # Of the stored bytes (after EXIF stripping), so a duplicate can be spotted.
    sha256 = models.CharField(max_length=64, db_index=True)
    original_filename = models.CharField(max_length=120, blank=True)

    # Null until a Save attaches it to a record. An unattached upload expires.
    attached_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)

    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    deleted_reason = models.CharField(max_length=20, choices=DELETED_REASON_CHOICES, blank=True)
    # When the bytes were actually removed from storage (the row stays).
    blob_removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["patient", "-created_at"]),
            models.Index(fields=["organization", "category"]),
        ]

    def __str__(self) -> str:
        return f"{self.get_category_display()} {self.pk}"

    @property
    def is_attached(self) -> bool:
        return self.attached_at is not None

    @property
    def has_file(self) -> bool:
        return not self.is_deleted and self.blob_removed_at is None


class DocumentExtraction(UUIDPrimaryKeyModel, TimeStampedModel):
    PURPOSE_ID_DOCUMENT = "id_document"
    PURPOSE_PREGNANCY_RECORD = "pregnancy_record"
    PURPOSE_LAB_REPORT = "lab_report"
    PURPOSE_CHOICES = [
        (PURPOSE_ID_DOCUMENT, "Identity pre-fill"),
        (PURPOSE_PREGNANCY_RECORD, "Pregnancy pre-fill"),
        (PURPOSE_LAB_REPORT, "Lab report review"),
    ]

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

    asset = models.ForeignKey(MediaAsset, on_delete=models.PROTECT, related_name="extractions")
    # Copied from the asset: the RLS path, and null for her own pre-hospital upload.
    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="document_extractions",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    purpose = models.CharField(max_length=20, choices=PURPOSE_CHOICES)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_QUEUED, db_index=True)
    # {form_key: {value, confidence, page, box, needs_attention, source_text}}; a
    # lab report has {"collected_on": {...}, "results": [{analyte, ...}, ...]}.
    fields = models.JSONField(default=dict, blank=True)
    # The OCR'd text segments {text, confidence, page, box}, for highlighting and
    # for a person to read what the engine saw. Cleared with the file.
    lines = models.JSONField(default=list, blank=True)
    engine = models.CharField(max_length=20, blank=True)
    languages = models.CharField(max_length=20, blank=True)
    error_code = models.CharField(max_length=40, blank=True)
    error = models.CharField(max_length=255, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    ocr_ms = models.PositiveIntegerField(null=True, blank=True)
    total_ms = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.purpose} extraction {self.pk} ({self.status})"

    @property
    def is_finished(self) -> bool:
        return self.status in (self.STATUS_READY, self.STATUS_FAILED)
