"""The NGO band programme (Phase 10A).

Tenancy: every table here carries ``ngo`` and is under RLS on
``app.current_ngo_id`` (fail-closed, like every hospital table on
``app.current_org_id``). ``BandApplication`` also carries the submitting
hospital (``organization``) for a hospital-made application, so that hospital
sees its own submissions.

What an NGO sees of a mother: her name, area and band only, and her name only
while she agrees to the NGO band programme (``ngo_band_programme`` consent,
D22) -- withdrawn consent hides it again. Never a pregnancy, a patient id, a
reading, a risk or a note: nothing here points at hospital clinical data.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel
from momcare_platform.core.organization.models import AppendOnlyModel

SUBSIDY_FULL = "full"
SUBSIDY_PARTIAL = "partial"
SUBSIDY_STANDARD = "standard"
# Tracking only: no money moves through MomCare (billing is out, D2).
SUBSIDY_CHOICES = [
    (SUBSIDY_FULL, "Fully subsidised"),
    (SUBSIDY_PARTIAL, "Partly subsidised"),
    (SUBSIDY_STANDARD, "Standard"),
]


class BandApplication(UUIDPrimaryKeyModel, TimeStampedModel):
    """A request for a band: from her app ("Apply for a Band", allowed before
    she is enrolled at any hospital, D18) or made by a hospital for one of its
    patients. The NGO approves or rejects it and allocates a band."""

    SOURCE_MOTHER_APP = "mother_app"
    SOURCE_HOSPITAL = "hospital"
    SOURCE_CHOICES = [(SOURCE_MOTHER_APP, "Mother's app"), (SOURCE_HOSPITAL, "Hospital")]

    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [(STATUS_PENDING, "Pending"), (STATUS_APPROVED, "Approved"), (STATUS_REJECTED, "Rejected")]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="band_applications")
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    # Her account (null when a hospital applied for a patient with no app account).
    applicant_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="band_applications"
    )
    # Copied at the time; shown to the NGO only while she consents.
    applicant_name = models.CharField(max_length=130)
    # The hospital that applied on her behalf (source = hospital), and its name.
    organization = models.ForeignKey(
        "organization.Organization", null=True, blank=True, on_delete=models.PROTECT, related_name="band_applications"
    )
    hospital_name = models.CharField(max_length=150, blank=True)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Her area, from the geo tables: what the NGO routes on.
    country_code = models.CharField(max_length=2)
    admin1 = models.ForeignKey("geo.AdminArea", on_delete=models.PROTECT, related_name="+")
    admin2 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    # Her ``ngo_band_programme`` consent row at the time she (or the hospital
    # for her) applied. Read live, never copied: withdrawing it updates this
    # row, and the NGO stops seeing her name at once.
    consent_record = models.ForeignKey(
        "patients.PatientConsent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Why she is asking, in her own words (or the hospital's). Not clinical
    # detail: the form says so, and the NGO reads it.
    applicant_note = models.CharField(max_length=500, blank=True)

    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    # The NGO's own notes on eligibility (household, distance, need).
    eligibility_notes = models.TextField(blank=True)
    decision_note = models.TextField(blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    allocated_device = models.ForeignKey(
        "monitoring.Device", null=True, blank=True, on_delete=models.PROTECT, related_name="band_applications"
    )
    allocated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["ngo", "status", "-created_at"])]

    def __str__(self) -> str:
        return f"Band application {self.pk} ({self.status})"


class BandLoan(UUIDPrimaryKeyModel, TimeStampedModel):
    """A band lent to a mother (her account) or to a hospital. The NGO keeps
    ownership; the loan ends when the band is back (``returned_at``)."""

    BORROWER_MOTHER = "mother"
    BORROWER_HOSPITAL = "hospital"
    BORROWER_CHOICES = [(BORROWER_MOTHER, "Mother"), (BORROWER_HOSPITAL, "Hospital")]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="band_loans")
    device = models.ForeignKey("monitoring.Device", on_delete=models.PROTECT, related_name="band_loans")
    application = models.ForeignKey(
        BandApplication, null=True, blank=True, on_delete=models.PROTECT, related_name="loans"
    )
    borrower_kind = models.CharField(max_length=10, choices=BORROWER_CHOICES)
    borrower_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="band_loans"
    )
    borrower_organization = models.ForeignKey(
        "organization.Organization", null=True, blank=True, on_delete=models.PROTECT, related_name="band_loans"
    )
    holder_name = models.CharField(max_length=130, blank=True)
    hospital_name = models.CharField(max_length=150, blank=True)
    subsidy_level = models.CharField(max_length=10, choices=SUBSIDY_CHOICES, default=SUBSIDY_STANDARD)
    loaned_at = models.DateTimeField(default=timezone.now)
    due_back_on = models.DateField(null=True, blank=True)
    recall_requested_at = models.DateTimeField(null=True, blank=True)
    recall_reason = models.TextField(blank=True)
    returned_at = models.DateTimeField(null=True, blank=True)
    loaned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-loaned_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["device"], condition=models.Q(returned_at__isnull=True), name="one_open_loan_per_band"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(borrower_kind="mother", borrower_user__isnull=False)
                    | models.Q(borrower_kind="hospital", borrower_organization__isnull=False)
                ),
                name="band_loan_has_its_borrower",
            ),
        ]

    @property
    def is_open(self) -> bool:
        return self.returned_at is None


class BandEvent(UUIDPrimaryKeyModel, AppendOnlyModel):
    """The life of one NGO band, newest last in the API. Append-only (model
    guard plus a database trigger)."""

    TYPE_ADDED = "added"
    TYPE_ALLOCATED = "allocated"
    TYPE_LOANED = "loaned"
    TYPE_RECALL_REQUESTED = "recall_requested"
    TYPE_RETURNED = "returned"
    TYPE_RESTOCKED = "restocked"
    TYPE_RETIRED = "retired"
    TYPE_CHOICES = [
        (TYPE_ADDED, "Added to stock"),
        (TYPE_ALLOCATED, "Allocated to a mother"),
        (TYPE_LOANED, "Lent to a hospital"),
        (TYPE_RECALL_REQUESTED, "Recall requested"),
        (TYPE_RETURNED, "Returned"),
        (TYPE_RESTOCKED, "Back in stock"),
        (TYPE_RETIRED, "Retired"),
    ]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="band_events")
    device = models.ForeignKey("monitoring.Device", on_delete=models.PROTECT, related_name="band_events")
    event_type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    note = models.CharField(max_length=500, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["device", "created_at"])]


class NgoTask(UUIDPrimaryKeyModel, TimeStampedModel):
    """A field follow-up for a coordinator (the Community Health Toolkit
    pattern): a band gone quiet, a band repeatedly flat, a band due back.
    Generated by ``manage.py generate_ngo_tasks`` (and the beat task), one open
    task per band and kind; a coordinator works and completes it.

    Phase 21 (design §1.2 gap 4, the first step of Phase 22's generalisation):
    a task is about **one subject** -- a band (``device``) or a woman in the
    NGO's own register (``community_member``), never both (CHECK). Community
    tasks are opened when a person must act, not by a sweep (design X9): a
    referral the hospital says she did not attend, or a danger sign found at a
    home visit with no referral sent.

    Phase 22 (the rest of the generalisation): two more subjects, a supply item
    (``low_stock``: on hand at or below its reorder level) and a training
    record (``certification_expiring``: expires within 30 days), both opened by
    the ``generate_ngo_tasks`` sweep and closed by it once restocked / renewed.
    Exactly one subject per task (CHECK)."""

    TYPE_BAND_OFFLINE = "band_offline"
    TYPE_LOW_BATTERY = "low_battery_repeated"
    TYPE_RETURN_DUE = "return_due"
    TYPE_REFERRAL_FOLLOW_UP = "referral_follow_up"
    TYPE_DANGER_SIGN_FOLLOW_UP = "danger_sign_follow_up"
    TYPE_LOW_STOCK = "low_stock"
    TYPE_CERTIFICATION_EXPIRING = "certification_expiring"
    TYPE_CHOICES = [
        (TYPE_BAND_OFFLINE, "Band offline"),
        (TYPE_LOW_BATTERY, "Battery repeatedly low"),
        (TYPE_RETURN_DUE, "Band due back"),
        (TYPE_REFERRAL_FOLLOW_UP, "Referral: follow her up"),
        (TYPE_DANGER_SIGN_FOLLOW_UP, "Danger sign at a home visit, no referral sent"),
        (TYPE_LOW_STOCK, "Supply low: reorder"),
        (TYPE_CERTIFICATION_EXPIRING, "Training certificate expiring"),
    ]
    BAND_TYPES = (TYPE_BAND_OFFLINE, TYPE_LOW_BATTERY, TYPE_RETURN_DUE)

    STATUS_OPEN = "open"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_DONE = "done"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_OPEN, "Open"),
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_DONE, "Done"),
        (STATUS_CANCELLED, "Cancelled"),
    ]
    OPEN_STATUSES = (STATUS_OPEN, STATUS_IN_PROGRESS)

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="tasks")
    task_type = models.CharField(max_length=30, choices=TYPE_CHOICES)
    device = models.ForeignKey(
        "monitoring.Device", null=True, blank=True, on_delete=models.PROTECT, related_name="ngo_tasks"
    )
    loan = models.ForeignKey(BandLoan, null=True, blank=True, on_delete=models.PROTECT, related_name="tasks")
    # Phase 21: a woman in the NGO's register (the other possible subject) and,
    # for a referral follow-up, the referral.
    community_member = models.ForeignKey(
        "community.CommunityMember", null=True, blank=True, on_delete=models.PROTECT, related_name="tasks"
    )
    referral = models.ForeignKey(
        "community.CommunityReferral", null=True, blank=True, on_delete=models.PROTECT, related_name="tasks"
    )
    # Phase 22: a supply item running low, or a training certificate expiring.
    supply_item = models.ForeignKey(
        "supplies.SupplyItem", null=True, blank=True, on_delete=models.PROTECT, related_name="tasks"
    )
    training_record = models.ForeignKey(
        "emergencies.TrainingRecord", null=True, blank=True, on_delete=models.PROTECT, related_name="tasks"
    )
    title = models.CharField(max_length=200)
    detail = models.TextField(blank=True)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True)
    due_at = models.DateTimeField()
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="ngo_tasks"
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    resolution_note = models.TextField(blank=True)

    class Meta:
        ordering = ["due_at", "created_at"]
        indexes = [models.Index(fields=["ngo", "status", "due_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["device", "task_type"],
                condition=models.Q(status__in=["open", "in_progress"]),
                name="one_open_task_per_band_and_kind",
            ),
            models.UniqueConstraint(
                fields=["community_member", "task_type"],
                condition=models.Q(status__in=["open", "in_progress"]),
                name="one_open_task_per_member_and_kind",
            ),
            models.UniqueConstraint(
                fields=["supply_item", "task_type"],
                condition=models.Q(status__in=["open", "in_progress"]),
                name="one_open_task_per_supply_item_and_kind",
            ),
            models.UniqueConstraint(
                fields=["training_record", "task_type"],
                condition=models.Q(status__in=["open", "in_progress"]),
                name="one_open_task_per_training_record_and_kind",
            ),
            # Exactly one subject (Phase 22: of four).
            models.CheckConstraint(
                condition=(
                    models.Q(
                        device__isnull=False,
                        community_member__isnull=True,
                        supply_item__isnull=True,
                        training_record__isnull=True,
                    )
                    | models.Q(
                        device__isnull=True,
                        community_member__isnull=False,
                        supply_item__isnull=True,
                        training_record__isnull=True,
                    )
                    | models.Q(
                        device__isnull=True,
                        community_member__isnull=True,
                        supply_item__isnull=False,
                        training_record__isnull=True,
                    )
                    | models.Q(
                        device__isnull=True,
                        community_member__isnull=True,
                        supply_item__isnull=True,
                        training_record__isnull=False,
                    )
                ),
                name="ngo_task_exactly_one_subject",
            ),
        ]

    @property
    def is_overdue(self) -> bool:
        return self.status in self.OPEN_STATUSES and self.due_at < timezone.now()
