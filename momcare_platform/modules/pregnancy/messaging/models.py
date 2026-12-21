"""Safe two-way messages between a patient and her care team (21 Dec 2026,
``docs/design/2026-12-21-care-messaging-design.md``).

Replaces the earlier "no replies" rule (her messages were refused because
nobody watched that channel) with five safeguards: enrolled women only behind
the hospital switch ``care_messages``; every message of hers is OWNED (it opens
or joins one ``ClinicalTask`` for a named person on her care team, due within
24 hours); danger words never just sit (flagged urgent, her care team told at
once, her app shown the danger-sign card -- but **no Alert**: the ladder comes
only from her danger-sign report or SOS); "for anything urgent use SOS" in the
API's own status text; no message text in any email, push, notification, log
or Sentry event.

Tenancy: ``organization`` (her hospital when written; RLS fail-closed on it,
``messaging.0002``). On a transfer the conversation is **kept with the
sender** (``transfers.services.KEPT_WITH_SENDER``): it is the sender's staff
work, and the open ones are closed as ``transferred``.

Never deleted, text never edited: a DB trigger refuses a DELETE and any UPDATE
except ``organization_id`` and the read / handled stamps -- each stamp set once.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel

MAX_TEXT = 1000
MAX_NOTE = 500


class CareMessage(UUIDPrimaryKeyModel, TimeStampedModel):
    FROM_PATIENT = "from_patient"
    FROM_TEAM = "from_team"
    DIRECTION_CHOICES = [(FROM_PATIENT, "From her"), (FROM_TEAM, "From her care team")]

    URGENT_DANGER_SIGN = "danger_sign"
    URGENT_SELF_HARM = "self_harm"
    URGENT_REASON_CHOICES = [
        ("", "Not urgent"),
        (URGENT_DANGER_SIGN, "Names a danger sign"),
        (URGENT_SELF_HARM, "Words about harming herself"),
    ]

    HANDLED_REPLY = "reply"
    HANDLED_MARKED = "marked"
    HANDLED_TASK = "task_completed"
    HANDLED_TRANSFER = "transferred"
    HANDLED_CHOICES = [
        ("", "Open"),
        (HANDLED_REPLY, "Answered by a reply"),
        (HANDLED_MARKED, "Marked handled without a reply"),
        (HANDLED_TASK, "Its task was completed"),
        (HANDLED_TRANSFER, "Closed: she was transferred"),
    ]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="care_messages")
    # Her open pregnancy when written (her messages always have one; a team
    # message to a discharged mother may not).
    pregnancy = models.ForeignKey(
        "patients.Pregnancy", on_delete=models.PROTECT, null=True, blank=True, related_name="care_messages"
    )
    direction = models.CharField(max_length=15, choices=DIRECTION_CHOICES)
    # NOT NULL: prefetched, never select_related (Phase 11 rule).
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    text = models.TextField()
    urgent = models.BooleanField(default=False)
    urgent_reason = models.CharField(max_length=15, choices=URGENT_REASON_CHOICES, blank=True, default="")
    # Catalogue codes only (symptoms/catalogue.py), never her words.
    danger_codes = models.JSONField(default=list, blank=True)
    # Her side: when she opened a team message.
    read_by_patient_at = models.DateTimeField(null=True, blank=True)
    # Her messages only: the reply target and who closed it.
    due_at = models.DateTimeField(null=True, blank=True)
    handled_at = models.DateTimeField(null=True, blank=True)
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    handled_how = models.CharField(max_length=15, choices=HANDLED_CHOICES, blank=True, default="")
    handled_note = models.CharField(max_length=MAX_NOTE, blank=True, default="")
    # The ClinicalTask that owns her open messages (one open per conversation).
    task = models.ForeignKey(
        "clinical_tasks.ClinicalTask", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    # Her app's id (core/common/sync.py rule): a retry answers the stored row.
    client_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["patient", "-created_at"], name="caremsg_patient_created"),
            models.Index(fields=["organization", "direction", "handled_at"], name="caremsg_org_open"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["patient", "client_id"],
                condition=models.Q(client_id__isnull=False),
                name="one_care_message_per_client_id",
            ),
            models.CheckConstraint(
                condition=models.Q(direction__in=["from_patient", "from_team"]), name="caremsg_direction"
            ),
            # Only her messages are owned work (a due time, urgency, handling).
            models.CheckConstraint(
                condition=models.Q(direction="from_patient")
                | models.Q(urgent=False, due_at__isnull=True, handled_at__isnull=True),
                name="caremsg_team_message_is_not_work",
            ),
            models.CheckConstraint(
                condition=models.Q(urgent=False, urgent_reason="")
                | models.Q(urgent=True, urgent_reason__in=["danger_sign", "self_harm"]),
                name="caremsg_urgent_has_reason",
            ),
            models.CheckConstraint(
                condition=models.Q(handled_at__isnull=True, handled_how="")
                | models.Q(handled_at__isnull=False) & ~models.Q(handled_how=""),
                name="caremsg_handled_has_how",
            ),
        ]

    def __str__(self) -> str:
        return f"Care message {self.pk} ({self.direction})"

    @property
    def is_open(self) -> bool:
        return self.direction == self.FROM_PATIENT and self.handled_at is None
