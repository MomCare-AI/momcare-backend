"""Announcements and the support desk (Phase 20, design A5).

**Announcement**: platform news the console publishes to some portals (and
optionally some roles, hospitals or NGOs), shown above each client's feed for
the time it runs. Platform content (no RLS, design 4.1): nothing is fanned out
into notification rows -- a patient-app audience could be 100,000 rows -- the
list is computed per caller on read (``GET /api/announcements/``), and
``AnnouncementDismissal`` (user-keyed, no RLS) remembers who closed which.

**SupportTicket / SupportMessage**: a request from a hospital's staff or an
NGO's members to the MomCare team, and its conversation. Tenant data: each row
carries the requester's tenant -- ``organization`` XOR ``ngo`` -- and the RLS
policy admits exactly that tenant (plus the console's bypass). A console
**internal note** (``is_internal``) is never visible to a tenant session, in the
database as well as in the views. Messages are append-only: the one change the
database allows is the platform team's **redaction** of a message that should
never have been written (patient details), which replaces the body and records
who and why.

**No PHI by design**: no attachments; no field links a ticket to a patient,
pregnancy or any record; the requester confirms "no patient details" when
opening one; the text is screened for identifiers before it is stored
(``phi.py``: national-ID numbers, and her hospital's patients' MRNs, national
IDs, phones and emails); the console never resolves anything in a ticket into
clinical data; and a slip can be redacted.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel

PORTAL_CHOICES = [
    ("platform", "Platform console"),
    ("hospital", "Hospital portal"),
    ("ngo", "NGO portal"),
    ("patient_app", "Patient app"),
    ("family_app", "Family app"),
    ("ngo_field_app", "NGO field app"),
]


class Announcement(UUIDPrimaryKeyModel, TimeStampedModel):
    SEVERITY_INFO = "info"
    SEVERITY_WARNING = "warning"
    SEVERITY_MAINTENANCE = "maintenance"
    SEVERITY_CHOICES = [
        (SEVERITY_INFO, "Information"),
        (SEVERITY_WARNING, "Warning"),
        (SEVERITY_MAINTENANCE, "Planned maintenance"),
    ]
    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_WITHDRAWN = "withdrawn"
    STATUS_CHOICES = [(STATUS_DRAFT, "Draft"), (STATUS_PUBLISHED, "Published"), (STATUS_WITHDRAWN, "Withdrawn")]

    title = models.CharField(max_length=120)
    body = models.TextField()
    severity = models.CharField(max_length=12, choices=SEVERITY_CHOICES, default=SEVERITY_INFO)
    # Who it is for: at least one portal; optionally only some roles; optionally
    # only some hospitals and/or NGOs (empty = every one in those portals).
    audience_portals = models.JSONField(default=list)
    audience_roles = models.JSONField(default=list, blank=True)
    organization_ids = models.JSONField(default=list, blank=True)
    ngo_ids = models.JSONField(default=list, blank=True)
    # Null start = from publication; null end = until withdrawn.
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    published_at = models.DateTimeField(null=True, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdraw_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "starts_at"])]

    def __str__(self) -> str:
        return f"{self.title} ({self.status})"


class AnnouncementDismissal(UUIDPrimaryKeyModel):
    announcement = models.ForeignKey(Announcement, on_delete=models.PROTECT, related_name="dismissals")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["announcement", "user"], name="one_dismissal_per_user")]


class SupportTicket(UUIDPrimaryKeyModel, TimeStampedModel):
    CATEGORY_ACCOUNT = "account"
    CATEGORY_BILLING = "billing"
    CATEGORY_BUG = "bug"
    CATEGORY_DATA_CORRECTION = "data_correction"
    CATEGORY_FEATURE_REQUEST = "feature_request"
    CATEGORY_OTHER = "other"
    CATEGORY_CHOICES = [
        (CATEGORY_ACCOUNT, "Account or sign-in"),
        (CATEGORY_BILLING, "Billing"),
        (CATEGORY_BUG, "Something is not working"),
        (CATEGORY_DATA_CORRECTION, "Data correction"),
        (CATEGORY_FEATURE_REQUEST, "Feature request"),
        (CATEGORY_OTHER, "Other"),
    ]
    PRIORITY_LOW = "low"
    PRIORITY_NORMAL = "normal"
    PRIORITY_HIGH = "high"
    PRIORITY_URGENT = "urgent"
    PRIORITY_CHOICES = [
        (PRIORITY_LOW, "Low"),
        (PRIORITY_NORMAL, "Normal"),
        (PRIORITY_HIGH, "High"),
        (PRIORITY_URGENT, "Urgent"),
    ]
    STATUS_OPEN = "open"
    STATUS_WAITING_ON_CUSTOMER = "waiting_on_customer"
    STATUS_WAITING_ON_PLATFORM = "waiting_on_platform"
    STATUS_RESOLVED = "resolved"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [
        (STATUS_OPEN, "Open"),
        (STATUS_WAITING_ON_CUSTOMER, "Waiting on you"),
        (STATUS_WAITING_ON_PLATFORM, "Waiting on MomCare"),
        (STATUS_RESOLVED, "Resolved"),
        (STATUS_CLOSED, "Closed"),
    ]
    SUBJECT_REDACTED = "[Subject removed by the MomCare team]"

    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    # Copied at the time, so no read ever joins across a tenant boundary.
    requester_name = models.CharField(max_length=200)
    requester_email = models.CharField(max_length=254)
    requester_role = models.CharField(max_length=30)
    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    tenant_name = models.CharField(max_length=255)
    subject = models.CharField(max_length=150)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES, default=PRIORITY_NORMAL)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True)
    # A platform admin working on it (never shown to the tenant by name).
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    last_message_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    subject_redacted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-last_message_at"]
        constraints = [
            # Exactly one tenant: the requester's hospital or NGO.
            models.CheckConstraint(
                condition=(Q(organization__isnull=False) & Q(ngo__isnull=True))
                | (Q(organization__isnull=True) & Q(ngo__isnull=False)),
                name="support_ticket_one_tenant",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "-last_message_at"]),
            models.Index(fields=["ngo", "-last_message_at"]),
            models.Index(fields=["status", "-last_message_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.reference} {self.subject}"

    @property
    def reference(self) -> str:
        return f"T-{self.pk.hex[:8].upper()}"

    @property
    def is_closed(self) -> bool:
        return self.status == self.STATUS_CLOSED


class SupportMessage(UUIDPrimaryKeyModel):
    BODY_REDACTED = (
        "[Removed by the MomCare team: this message contained details that must not be in a support request.]"
    )

    ticket = models.ForeignKey(SupportTicket, on_delete=models.PROTECT, related_name="messages")
    # The ticket's tenant, copied: the RLS policy compares the row's own columns.
    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    author_name = models.CharField(max_length=200)
    from_platform = models.BooleanField(default=False)
    # A console note between platform admins: never shown to the tenant.
    is_internal = models.BooleanField(default=False)
    body = models.TextField()
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    redacted_at = models.DateTimeField(null=True, blank=True)
    redacted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    redaction_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(is_internal=False) | Q(from_platform=True), name="support_internal_note_is_platform"
            ),
        ]

    def __str__(self) -> str:
        return f"Message on {self.ticket_id}"
