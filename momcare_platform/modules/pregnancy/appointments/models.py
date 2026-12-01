"""Staff availability and patient appointments (Phase 8, MC-029...031, MC-045).

``AvailabilitySlot`` is one bookable stretch of one staff member's time at one
location. Capacity is 1 (a database check): a slot is one appointment.
``Appointment`` is her booking of a slot. The time, place and person are
copied from the slot when booked, so the calendar keeps saying what was agreed
even if the slot is later changed or withdrawn.

No double booking, held twice: ``select_for_update`` on the slot row while
booking, and a partial unique index -- one booked/completed/no-show
appointment per slot (a cancelled or rescheduled one frees it).

Rescheduling closes the old appointment as ``rescheduled`` and books a new one
pointing back at it (``rescheduled_from``), so the history shows the move.
No fees (billing is deferred, D2). Nothing is ever deleted: a withdrawn slot
is deactivated.

Tenancy: ``organization`` on both (from the location / the patient) is the
RLS path and the scoping lookup.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import Deactivatable, TimeStampedModel, UUIDPrimaryKeyModel

TYPE_ANC_VISIT = "anc_visit"
TYPE_LAB = "lab"
TYPE_ULTRASOUND = "ultrasound"
TYPE_REVIEW = "review"
TYPE_CHOICES = [
    (TYPE_ANC_VISIT, "Antenatal visit"),
    (TYPE_LAB, "Lab tests"),
    (TYPE_ULTRASOUND, "Ultrasound"),
    (TYPE_REVIEW, "Review"),
]


class AvailabilitySlot(UUIDPrimaryKeyModel, Deactivatable, TimeStampedModel):
    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    location = models.ForeignKey("locations.Location", on_delete=models.PROTECT, related_name="availability_slots")
    staff = models.ForeignKey("staff.Staff", on_delete=models.PROTECT, related_name="availability_slots")
    starts_at = models.DateTimeField(db_index=True)
    ends_at = models.DateTimeField()
    # Blank: any type may be booked into it.
    appointment_type = models.CharField(max_length=20, choices=TYPE_CHOICES, blank=True)
    capacity = models.PositiveSmallIntegerField(default=1)
    notes = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["starts_at"]
        indexes = [models.Index(fields=["organization", "starts_at"]), models.Index(fields=["staff", "starts_at"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")), name="slot_ends_after_start"
            ),
            models.CheckConstraint(condition=models.Q(capacity=1), name="slot_capacity_one"),
        ]

    def __str__(self) -> str:
        return f"Slot {self.starts_at:%Y-%m-%d %H:%M} ({self.staff_id})"


class Appointment(UUIDPrimaryKeyModel, TimeStampedModel):
    STATUS_BOOKED = "booked"
    STATUS_RESCHEDULED = "rescheduled"
    STATUS_CANCELLED = "cancelled"
    STATUS_COMPLETED = "completed"
    STATUS_NO_SHOW = "no_show"
    STATUS_CHOICES = [
        (STATUS_BOOKED, "Booked"),
        (STATUS_RESCHEDULED, "Moved to another time"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_NO_SHOW, "Did not attend"),
    ]
    # The statuses that hold their slot.
    HOLDS_SLOT = (STATUS_BOOKED, STATUS_COMPLETED, STATUS_NO_SHOW)

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="appointments")
    pregnancy = models.ForeignKey(
        "patients.Pregnancy", on_delete=models.PROTECT, null=True, blank=True, related_name="appointments"
    )
    slot = models.ForeignKey(AvailabilitySlot, on_delete=models.PROTECT, related_name="appointments")
    location = models.ForeignKey("locations.Location", on_delete=models.PROTECT, related_name="appointments")
    staff = models.ForeignKey("staff.Staff", on_delete=models.PROTECT, related_name="appointments")
    appointment_type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    starts_at = models.DateTimeField(db_index=True)
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_BOOKED, db_index=True)
    # Her reason for the visit, in her words; staff_notes are never shown to her.
    reason = models.CharField(max_length=500, blank=True)
    staff_notes = models.TextField(blank=True)
    booked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    rescheduled_from = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="rescheduled_to"
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    cancel_reason = models.CharField(max_length=500, blank=True)
    no_show_marked_at = models.DateTimeField(null=True, blank=True)
    no_show_marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    reminder_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["starts_at"]
        indexes = [
            models.Index(fields=["organization", "starts_at"]),
            models.Index(fields=["patient", "-starts_at"]),
            models.Index(fields=["status", "starts_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["slot"],
                condition=models.Q(status__in=("booked", "completed", "no_show")),
                name="one_appointment_per_slot",
            )
        ]

    def __str__(self) -> str:
        return f"{self.get_appointment_type_display()} {self.starts_at:%Y-%m-%d %H:%M} ({self.status})"
