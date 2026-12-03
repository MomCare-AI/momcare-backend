"""Patient transfer between hospitals (Phase 11, D24).

Three tables, three tenancy shapes:

- ``PatientTransfer``: the request and its decision. It belongs to **two**
  hospitals at once, so its RLS policy admits either ``from_organization`` or
  ``to_organization``. Everything either side reads about the other hospital
  (its name, the requester's name) is copied onto the row when it is written:
  under RLS the sender cannot read the receiver's ``Organization`` row, nor the
  receiver the sender's users, so a join there would make the row vanish (an
  inner join to an invisible row) or raise (a lazy foreign-key read).
- ``PatientTransferEvent``: append-only history of every step, visible to both
  hospitals through its transfer. This is "every step in the audit log for
  both hospitals": ``AuditLog`` rows are scoped to the acting user's own
  hospital, so neither side could ever see the other's.
- ``TransferredPatientSnapshot`` + ``TransferSnapshotItem``: the sender's
  read-only history (builder's call, see the design doc): a frozen copy of
  what the sender held, written inside the acceptance transaction with
  ``organization = sender``. No live table's policy changes, and "nothing after
  the transfer date" is true by construction -- the copy is never updated
  (append-only, ORM guard and database trigger).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel
from momcare_platform.core.organization.models import AppendOnlyModel

REASON_HIGHER_CARE = "higher_level_care"
REASON_SPECIALIST = "specialist_service"
REASON_RELOCATION = "relocation"
REASON_PATIENT_REQUEST = "patient_request"
REASON_CAPACITY = "capacity"
REASON_OTHER = "other"
REASON_CHOICES = [
    (REASON_HIGHER_CARE, "Needs a higher level of care"),
    (REASON_SPECIALIST, "Needs a specialist service"),
    (REASON_RELOCATION, "She is moving to another area"),
    (REASON_PATIENT_REQUEST, "She asked to move"),
    (REASON_CAPACITY, "Capacity at this hospital"),
    (REASON_OTHER, "Other"),
]


class PatientTransfer(UUIDPrimaryKeyModel, TimeStampedModel):
    """One request to move her record from one hospital to another.

    ``requested -> accepted | declined | cancelled``, and ``accepted ->
    completed``. Acceptance and completion happen in one transaction (the move
    either happens entirely or not at all), so outside it a transfer is seen as
    requested, declined, cancelled or completed; ``accepted`` exists so the
    step is named in the history and in the status set the clients know.
    """

    STATUS_REQUESTED = "requested"
    STATUS_ACCEPTED = "accepted"
    STATUS_DECLINED = "declined"
    STATUS_CANCELLED = "cancelled"
    STATUS_COMPLETED = "completed"
    STATUS_CHOICES = [
        (STATUS_REQUESTED, "Requested"),
        (STATUS_ACCEPTED, "Accepted"),
        (STATUS_DECLINED, "Declined"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_COMPLETED, "Completed"),
    ]
    OPEN_STATUSES = (STATUS_REQUESTED, STATUS_ACCEPTED)

    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="transfers")
    from_organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, related_name="outgoing_transfers"
    )
    # Where she was within the sender (location-scoped staff of the sender).
    from_location = models.ForeignKey(
        "locations.Location", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    to_organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, related_name="incoming_transfers"
    )
    # The branch the sender asked for (optional); the receiver may choose
    # another when it accepts. ``final_location`` is where she landed.
    to_location = models.ForeignKey(
        "locations.Location", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    final_location = models.ForeignKey(
        "locations.Location", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    # Copied when written, never joined (see the module docstring).
    from_organization_name = models.CharField(max_length=200)
    to_organization_name = models.CharField(max_length=200)
    to_location_name = models.CharField(max_length=200, blank=True)
    final_location_name = models.CharField(max_length=200, blank=True)

    reason = models.CharField(max_length=30, choices=REASON_CHOICES)
    # The referral note, written by the sender for the receiver. The one place
    # the sender chooses what clinical context to share before acceptance.
    note = models.TextField(blank=True)
    # Her identity as the receiver may see it before accepting (minimal
    # disclosure): name, date of birth, a masked national ID, her city. Frozen
    # at the request so the receiver never reads her live (sender-owned) row.
    patient_summary = models.JSONField(default=dict)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_REQUESTED, db_index=True)

    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    requested_by_name = models.CharField(max_length=200)
    requested_at = models.DateTimeField(default=timezone.now, db_index=True)

    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    decided_by_name = models.CharField(max_length=200, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decline_reason = models.CharField(max_length=500, blank=True)

    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    cancelled_by_name = models.CharField(max_length=200, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=500, blank=True)

    completed_at = models.DateTimeField(null=True, blank=True)
    # What moved, by table, and what was done on the way (alerts re-routed,
    # appointments cancelled, band returned). Written on completion.
    summary = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-requested_at"]
        indexes = [
            models.Index(fields=["from_organization", "status", "-requested_at"]),
            models.Index(fields=["to_organization", "status", "-requested_at"]),
        ]
        constraints = [
            # One open transfer per patient: a second request while one is
            # waiting would let two hospitals race to accept the same woman.
            models.UniqueConstraint(
                fields=["patient"],
                condition=models.Q(status__in=("requested", "accepted")),
                name="one_open_transfer_per_patient",
            ),
            models.CheckConstraint(
                condition=~models.Q(from_organization=models.F("to_organization")),
                name="transfer_between_two_hospitals",
            ),
        ]

    def __str__(self) -> str:
        return f"Transfer {self.from_organization_name} -> {self.to_organization_name} ({self.status})"

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN_STATUSES


class PatientTransferEvent(UUIDPrimaryKeyModel, AppendOnlyModel):
    """Append-only: one row per step of one transfer, for both hospitals."""

    KIND_REQUESTED = "requested"
    KIND_ACCEPTED = "accepted"
    KIND_DECLINED = "declined"
    KIND_CANCELLED = "cancelled"
    KIND_COMPLETED = "completed"
    # An acceptance refused before anything moved (national-ID clash). The
    # transfer stays requested; the refusal is still on record.
    KIND_ACCEPT_BLOCKED = "accept_blocked"
    # The steps of the acceptance transaction, one each.
    KIND_SNAPSHOT_WRITTEN = "snapshot_written"
    KIND_RECORD_MOVED = "record_moved"
    KIND_CARE_TEAM_CLEARED = "care_team_cleared"
    KIND_ALERTS_REROUTED = "alerts_rerouted"
    KIND_APPOINTMENTS_CANCELLED = "appointments_cancelled"
    KIND_BAND_RETURNED = "band_returned"
    KIND_ACCOUNT_MOVED = "account_moved"
    KIND_PATIENT_NOTIFIED = "patient_notified"
    # Phase 17: her open tasks at the sender were cancelled (design 4.2).
    KIND_TASKS_CANCELLED = "tasks_cancelled"
    KIND_CHOICES = [
        (KIND_REQUESTED, "Requested"),
        (KIND_ACCEPTED, "Accepted"),
        (KIND_DECLINED, "Declined"),
        (KIND_CANCELLED, "Cancelled"),
        (KIND_COMPLETED, "Completed"),
        (KIND_ACCEPT_BLOCKED, "Acceptance refused"),
        (KIND_SNAPSHOT_WRITTEN, "Sender's history copy written"),
        (KIND_RECORD_MOVED, "Record moved"),
        (KIND_CARE_TEAM_CLEARED, "Care team cleared"),
        (KIND_ALERTS_REROUTED, "Live alerts re-routed"),
        (KIND_APPOINTMENTS_CANCELLED, "Future appointments cancelled"),
        (KIND_BAND_RETURNED, "Hospital band returned"),
        (KIND_ACCOUNT_MOVED, "Her app account moved"),
        (KIND_PATIENT_NOTIFIED, "She was notified"),
        (KIND_TASKS_CANCELLED, "Open tasks at the sender cancelled"),
    ]

    SIDE_SENDER = "sender"
    SIDE_RECEIVER = "receiver"
    SIDE_SYSTEM = "system"
    SIDE_CHOICES = [(SIDE_SENDER, "Sending hospital"), (SIDE_RECEIVER, "Receiving hospital"), (SIDE_SYSTEM, "System")]

    transfer = models.ForeignKey(PatientTransfer, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=30, choices=KIND_CHOICES)
    side = models.CharField(max_length=10, choices=SIDE_CHOICES)
    detail = models.CharField(max_length=255, blank=True)
    data = models.JSONField(default=dict, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    actor_name = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [models.Index(fields=["transfer", "created_at"])]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} - {self.detail}"


class TransferredPatientSnapshot(UUIDPrimaryKeyModel, AppendOnlyModel):
    """What the sending hospital held about her, frozen at the transfer.

    ``organization`` is the sender: the only tenant that ever sees the row.
    ``patient_ref`` is deliberately not a foreign key: her live record now
    belongs to another hospital, and nothing here may join to it.
    """

    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, related_name="transferred_patient_snapshots"
    )
    transfer = models.OneToOneField(PatientTransfer, on_delete=models.PROTECT, related_name="snapshot")
    # The sender's own branch she was at, so location-scoped staff of the
    # sender see the history of their own branch only.
    from_location = models.ForeignKey(
        "locations.Location", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    patient_ref = models.UUIDField(db_index=True)
    patient_name = models.CharField(max_length=130)
    transferred_to_name = models.CharField(max_length=200)
    transferred_at = models.DateTimeField(db_index=True)
    # Everything but the readings: identity, pregnancies, risk summary,
    # alerts, care plans, documents (metadata only), labs, symptoms,
    # medicines, instructions, appointments, notes, data bounds.
    data = models.JSONField(default=dict)
    reading_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-transferred_at"]
        indexes = [models.Index(fields=["organization", "-transferred_at"])]

    def __str__(self) -> str:
        return f"{self.patient_name} (transferred to {self.transferred_to_name})"


class TransferSnapshotItem(UUIDPrimaryKeyModel, AppendOnlyModel):
    """One frozen reading (with its risk result) of a snapshot.

    Rows rather than one JSON list: a band sends a reading every five
    minutes, so a pregnancy can hold tens of thousands, and the history must
    page through them rather than load one multi-megabyte document.
    """

    KIND_READING = "reading"
    KIND_CHOICES = [(KIND_READING, "Reading")]

    snapshot = models.ForeignKey(TransferredPatientSnapshot, on_delete=models.PROTECT, related_name="items")
    # The sender again (RLS on the row's own column, no join).
    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default=KIND_READING)
    occurred_at = models.DateTimeField()
    data = models.JSONField(default=dict)

    class Meta:
        ordering = ["-occurred_at"]
        indexes = [models.Index(fields=["snapshot", "kind", "-occurred_at"])]

    def __str__(self) -> str:
        return f"{self.kind} at {self.occurred_at:%Y-%m-%d %H:%M}"
