"""The clinician's task inbox and the SBAR shift handover (Phase 17, design C7).

A **task** is a staff work item ("recheck her BP at 6 pm", "book the OGTT"):
not an alert -- no escalation ladder, no email; the assignee is told in-app
(``task_assigned``). A **handover** is one clinician's end-of-shift summary of
the patients who need watching, one SBAR item per patient (situation,
background, assessment, recommendation), immutable once submitted.

Tenancy: every table carries its own ``organization`` (RLS fail-closed on it,
``clinical_tasks.0002``) and a ``location``: location-scoped roles (provider,
nurse, care manager) see their own branches (plus what is assigned to them or
written by them); the hospital administrator sees the whole hospital.

Transfer (design 4.2): all three are **kept with the sender** -- staff work at
the sender's sites. Her open tasks there are cancelled by the acceptance. The
patient's name is copied onto each task and handover item when written, so the
sender's record stays readable after she has moved (never a join across the
boundary).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel


class ClinicalTask(UUIDPrimaryKeyModel, TimeStampedModel):
    PRIORITY_ROUTINE = "routine"
    PRIORITY_SOON = "soon"
    PRIORITY_URGENT = "urgent"
    PRIORITY_CHOICES = [(PRIORITY_ROUTINE, "Routine"), (PRIORITY_SOON, "Soon"), (PRIORITY_URGENT, "Urgent")]

    SOURCE_MANUAL = "manual"
    SOURCE_REMINDER = "reminder"
    SOURCE_HANDOVER = "handover"
    SOURCE_REFERRAL = "referral"  # Phase 21 (community referrals)
    SOURCE_ALERT = "alert"
    # 21 Dec 2026 (care messaging): her messages waiting for a reply.
    SOURCE_MESSAGE = "message"
    SOURCE_CHOICES = [
        (SOURCE_MANUAL, "Written by staff"),
        (SOURCE_REMINDER, "From a clinical reminder"),
        (SOURCE_HANDOVER, "From a shift handover"),
        (SOURCE_REFERRAL, "From a community referral"),
        (SOURCE_ALERT, "From an alert"),
        (SOURCE_MESSAGE, "Her messages waiting for a reply"),
    ]

    STATUS_OPEN = "open"
    STATUS_DONE = "done"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [(STATUS_OPEN, "Open"), (STATUS_DONE, "Done"), (STATUS_CANCELLED, "Cancelled")]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    location = models.ForeignKey("locations.Location", on_delete=models.PROTECT, related_name="+")
    # Optional: a task need not be about one patient ("restock the BP cuffs").
    patient = models.ForeignKey(
        "patients.Patient", on_delete=models.PROTECT, null=True, blank=True, related_name="clinical_tasks"
    )
    pregnancy = models.ForeignKey(
        "patients.Pregnancy", on_delete=models.PROTECT, null=True, blank=True, related_name="clinical_tasks"
    )
    # Her name when the task was written: kept readable for the sender after a
    # transfer, when her live record is no longer theirs to read.
    patient_name = models.CharField(max_length=160, blank=True)
    title = models.CharField(max_length=200)
    detail = models.TextField(blank=True)
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES, default=PRIORITY_ROUTINE)
    due_at = models.DateTimeField(null=True, blank=True, db_index=True)
    assigned_to = models.ForeignKey(
        "staff.Staff", on_delete=models.PROTECT, null=True, blank=True, related_name="clinical_tasks"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default=SOURCE_MANUAL)
    # What it came from: the alert / handover id; for a reminder, the reminder
    # code (reminders are derived, they have no row of their own).
    source_id = models.UUIDField(null=True, blank=True)
    source_code = models.CharField(max_length=30, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    completion_note = models.TextField(blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    cancel_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "status", "due_at"], name="task_org_status_due"),
            models.Index(fields=["assigned_to", "status"], name="task_assignee_status"),
            models.Index(fields=["patient", "status"], name="task_patient_status"),
        ]
        constraints = [
            # A reminder becomes at most one open task per pregnancy.
            models.UniqueConstraint(
                fields=["pregnancy", "source_code"],
                condition=models.Q(status="open", source="reminder"),
                name="one_open_task_per_reminder",
            ),
            # Her open messages are one piece of work: one open task per woman.
            models.UniqueConstraint(
                fields=["patient"],
                condition=models.Q(status="open", source="message"),
                name="one_open_message_task_per_patient",
            ),
            models.CheckConstraint(
                condition=models.Q(pregnancy__isnull=True) | models.Q(patient__isnull=False),
                name="task_pregnancy_needs_patient",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.title} ({self.status})"

    @property
    def is_open(self) -> bool:
        return self.status == self.STATUS_OPEN


class ShiftHandover(UUIDPrimaryKeyModel, TimeStampedModel):
    STATUS_DRAFT = "draft"
    STATUS_SUBMITTED = "submitted"
    STATUS_ACKNOWLEDGED = "acknowledged"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_ACKNOWLEDGED, "Acknowledged"),
    ]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    location = models.ForeignKey("locations.Location", on_delete=models.PROTECT, related_name="+")
    from_staff = models.ForeignKey("staff.Staff", on_delete=models.PROTECT, related_name="handovers_given")
    # Optional: a handover may be left for whoever takes the next shift there.
    to_staff = models.ForeignKey(
        "staff.Staff", on_delete=models.PROTECT, null=True, blank=True, related_name="handovers_received"
    )
    shift_start = models.DateTimeField()
    shift_end = models.DateTimeField()
    note = models.TextField(blank=True)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-shift_end"]
        indexes = [models.Index(fields=["organization", "location", "-shift_end"], name="handover_org_loc_end")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(shift_end__gt=models.F("shift_start")), name="handover_shift_order"
            )
        ]

    def __str__(self) -> str:
        return f"Handover {self.shift_start:%Y-%m-%d %H:%M} ({self.status})"

    @property
    def is_draft(self) -> bool:
        return self.status == self.STATUS_DRAFT


class HandoverItem(UUIDPrimaryKeyModel):
    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    handover = models.ForeignKey(ShiftHandover, on_delete=models.PROTECT, related_name="items")
    # NOT NULL: prefetched, never joined (after a transfer the sender cannot
    # read her record; ``patient_name`` keeps the item readable).
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="+")
    patient_name = models.CharField(max_length=160)
    position = models.PositiveSmallIntegerField(default=0)
    situation = models.TextField(blank=True)
    background = models.TextField(blank=True)
    assessment = models.TextField(blank=True)
    recommendation = models.TextField(blank=True)
    # Open tasks about her that the next shift should pick up (ids checked at
    # write: this hospital's tasks about this patient).
    task_ids = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["handover", "position"]

    def __str__(self) -> str:
        return f"{self.patient_name} ({self.handover_id})"
