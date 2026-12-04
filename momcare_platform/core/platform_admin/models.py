"""The platform admin's own audit trail (Phase 9).

``AuditLog`` (organization app) records who read which patient's data inside a
hospital. This is the other half: what the platform team *did* -- approved or
suspended a hospital, decided a deactivation request, suspended an account,
forced a password reset, signed someone out, changed their own two-factor
sign-in, changed the AI settings. It feeds the console's Activity page.

Append-only (``AppendOnlyModel`` plus a database trigger), and readable only
through a ``bypass_rls()`` path: the table's RLS policy has no tenant clause at
all, so no hospital session can ever see a row, even one naming its hospital.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from momcare_platform.core.common.models import UUIDPrimaryKeyModel
from momcare_platform.core.organization.models import AppendOnlyModel


class PlatformAuditLog(UUIDPrimaryKeyModel, AppendOnlyModel):
    TARGET_ORGANIZATION = "organization"
    TARGET_DEACTIVATION_REQUEST = "deactivation_request"
    TARGET_USER = "user"
    TARGET_PLATFORM = "platform"
    # Phase 10A: an NGO application / tenant (``target_id`` is the Ngo's id;
    # ``organization`` stays null -- it names hospitals only).
    TARGET_NGO = "ngo"
    # Phase 15: a band model in the catalogue (``target_id`` is its id).
    TARGET_DEVICE_MODEL = "device_model"
    # Phase 20: a content version (``target_id`` is its id), an announcement,
    # a support ticket.
    TARGET_CONTENT = "content"
    TARGET_ANNOUNCEMENT = "announcement"
    TARGET_SUPPORT_TICKET = "support_ticket"
    TARGET_CHOICES = [
        (TARGET_ORGANIZATION, "Hospital"),
        (TARGET_DEACTIVATION_REQUEST, "Deactivation request"),
        (TARGET_USER, "User account"),
        (TARGET_PLATFORM, "Platform setting"),
        (TARGET_NGO, "NGO"),
        (TARGET_DEVICE_MODEL, "Band model"),
        (TARGET_CONTENT, "Content version"),
        (TARGET_ANNOUNCEMENT, "Announcement"),
        (TARGET_SUPPORT_TICKET, "Support ticket"),
    ]

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # Copied at the time, so the trail still reads correctly after a rename.
    actor_email = models.CharField(max_length=254, blank=True)
    # Dotted verb, e.g. "hospital.approve", "user.suspend", "mfa.enabled".
    action = models.CharField(max_length=60, db_index=True)
    target_type = models.CharField(max_length=30, choices=TARGET_CHOICES, db_index=True)
    target_id = models.CharField(max_length=64, blank=True)
    # A readable name for the target at the time (hospital name, account email).
    target_label = models.CharField(max_length=255, blank=True)
    organization = models.ForeignKey(
        "organization.Organization",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    note = models.TextField(blank=True)
    # Small structured facts (from/to status, counts). Never clinical data.
    metadata = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        default_permissions = ("add", "view")
        indexes = [models.Index(fields=["target_type", "target_id"])]

    def __str__(self) -> str:
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.actor_email} {self.action} {self.target_label}"
