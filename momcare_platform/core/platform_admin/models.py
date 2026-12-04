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
    # Phase 23: a plan, an invoice (``target_id`` its id; ``organization`` its
    # hospital), an admin IP rule, a retention setting (``target_id`` its key).
    TARGET_PLAN = "plan"
    TARGET_INVOICE = "invoice"
    TARGET_IP_RULE = "ip_rule"
    TARGET_RETENTION = "retention"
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
        (TARGET_PLAN, "Plan"),
        (TARGET_INVOICE, "Invoice"),
        (TARGET_IP_RULE, "Admin IP rule"),
        (TARGET_RETENTION, "Retention setting"),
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


class PlatformAdminIpRule(UUIDPrimaryKeyModel):
    """One network the platform admin may work from (Phase 23, design A6).

    While **any** rule is active, a platform-admin sign-in, every console
    request and every ``/admin/`` request from an address outside the active
    rules is refused (403 ``ip_not_allowed``, an ``AuthEvent`` ``ip_refused``).
    No active rule = no restriction (how the live system starts). The safe
    rollout lives in ``ip_rules.py``: a change that would shut out the caller's
    own address needs ``confirm_lockout``, and
    ``DJANGO_MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_DISABLED=true`` (a Railway
    variable) switches enforcement off whatever the table says.

    Platform-only RLS (only the bypass reads or writes it). Never deleted: a
    rule is switched off (``is_active``), and the audit log is its history.
    """

    cidr = models.CharField(max_length=50)
    label = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_active", "label"]

    def __str__(self) -> str:
        return f"{self.cidr} ({self.label}{'' if self.is_active else ', off'})"


class RetentionSetting(UUIDPrimaryKeyModel):
    """A platform admin's override of one *operational* retention period
    (Phase 23, design A8), inside the code's minimum and maximum
    (``core/common/retention.py``, the catalogue and the only reader). No row =
    the environment's value. Platform settings, not tenant data: no RLS (like
    the band-model catalogue)."""

    key = models.CharField(max_length=40, unique=True)
    value = models.PositiveIntegerField()
    reason = models.CharField(max_length=500, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.key} = {self.value}"
