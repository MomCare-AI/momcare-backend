"""Content versions: the override layer with approval (Phase 20, design A4/X10).

One ``ContentVersion`` row is one proposed wording of one piece of platform
content -- a tip, a week's pregnancy text, a consent text, an email template, a
danger sign's label or advice, a country's crisis helplines -- identified by
``kind`` and ``key`` (a tip's id, ``pregnancy-24``, a consent purpose, an email
key, a sign code, a country code).

**Code defaults always stay** (the tip table, the weekly seed, the email
templates, the danger-sign catalogue). A *published* version overrides its
key's default for as long as it is published; retiring it falls back to the
default; republishing an older version is the rollback. Readers never trust a
version blindly: each read re-validates the payload and falls back to the
default if it no longer passes (``services.resolve``).

**Workflow**: draft -> submitted -> approved -> published -> retired (and back
to published), or rejected. Only a draft is editable; from ``submitted`` on the
payload is **immutable** -- enforced by a database trigger
(``content.0002``), not just the API -- and a published consent text can never
be retired (a woman may have agreed to those exact words). Rows are never
deleted (the trigger refuses DELETE too).

**Tenancy**: none. This is platform content, the same for every hospital (like
``PregnancyTip`` and the geo tables): no RLS (design 4.1), written only through
the platform console.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models import Q

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel

KIND_TIP = "tip"
KIND_WEEKLY = "weekly_content"
KIND_CONSENT = "consent_text"
KIND_EMAIL = "email_template"
KIND_DANGER_SIGN = "danger_sign_text"
KIND_HELPLINE = "crisis_helpline"
KIND_CHOICES = [
    (KIND_TIP, "Pregnancy tip"),
    (KIND_WEEKLY, "Weekly pregnancy content"),
    (KIND_CONSENT, "Consent text"),
    (KIND_EMAIL, "Email template"),
    (KIND_DANGER_SIGN, "Danger-sign wording"),
    (KIND_HELPLINE, "Crisis helplines"),
]


class ContentVersion(UUIDPrimaryKeyModel, TimeStampedModel):
    STATUS_DRAFT = "draft"
    STATUS_SUBMITTED = "submitted"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_PUBLISHED = "published"
    STATUS_RETIRED = "retired"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_SUBMITTED, "Submitted for approval"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_PUBLISHED, "Published"),
        (STATUS_RETIRED, "Retired"),
    ]

    kind = models.CharField(max_length=30, choices=KIND_CHOICES, db_index=True)
    key = models.CharField(max_length=80)
    # 1, 2, 3 ... per (kind, key): what the console calls "version 3".
    number = models.PositiveIntegerField()
    # The complete content of this version (the fields the kind defines).
    payload = models.JSONField(default=dict)
    # A consent text's version id (``2026-12-10``), copied from the payload so
    # the database can keep it unique per purpose; empty for every other kind.
    label = models.CharField(max_length=32, blank=True, default="")
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    # The author's change note ("fixed the Urdu spelling"), and a rejection's reason.
    note = models.CharField(max_length=500, blank=True)
    rejection_reason = models.CharField(max_length=1000, blank=True)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    published_at = models.DateTimeField(null=True, blank=True)
    retired_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["kind", "key", "-number"]
        constraints = [
            models.UniqueConstraint(fields=["kind", "key", "number"], name="content_version_number_unique"),
            # One live override per key -- except consent texts, whose
            # published versions all stay (each is a wording someone agreed to).
            models.UniqueConstraint(
                fields=["kind", "key"],
                condition=Q(status="published") & ~Q(kind=KIND_CONSENT),
                name="content_one_published_per_key",
            ),
            # A consent text's version id names one wording, for ever.
            models.UniqueConstraint(
                fields=["kind", "key", "label"],
                condition=~Q(label="") & Q(status__in=["submitted", "approved", "published", "retired"]),
                name="content_consent_label_unique",
            ),
        ]
        indexes = [models.Index(fields=["kind", "status"])]

    def __str__(self) -> str:
        return f"{self.kind}/{self.key} v{self.number} ({self.status})"
