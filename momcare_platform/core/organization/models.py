from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from timezone_field import TimeZoneField

from momcare_platform.core.common import regions
from momcare_platform.core.common.models import AddressMixin, Deactivatable, TimeStampedModel, UUIDPrimaryKeyModel
from momcare_platform.core.common.storage import DatabaseStorage

DATE_FORMAT_CHOICES = [
    ("DD-MM-YYYY", "DD-MM-YYYY"),
    ("MM-DD-YYYY", "MM-DD-YYYY"),
    ("YYYY-MM-DD", "YYYY-MM-DD"),
]


class FileBlob(UUIDPrimaryKeyModel, TimeStampedModel):
    """Durable storage for every uploaded file project-wide, so an upload
    survives a Railway redeploy — see ``docs/PLAN.md`` item 1.

    Deliberately its own table, never a column on ``Organization`` or
    ``Staff`` directly: those tables are read on every authenticated
    request (tenant scoping, ``/auth/me/``), and a multi-megabyte blob
    inlined there would add real I/O weight to queries that never touch
    it. This table is looked up only by ``name``, when a file is actually
    opened, downloaded, or re-saved — see ``DatabaseStorage``
    (``core/common/storage.py``), the only thing that ever queries it.

    Lives here rather than in ``core.common``: that package holds no
    models of its own (shared base classes, permissions, scoping — see its
    own package docstring), and this is a genuine table needing a genuine
    migration. ``Staff.photo`` reaches across to this table the same way
    ``Organization`` reaches into ``staff.models`` for a property, below.
    """

    name = models.CharField(max_length=255, unique=True, db_index=True)
    content_type = models.CharField(max_length=100, blank=True)
    size = models.PositiveIntegerField()
    data = models.BinaryField()

    def __str__(self) -> str:
        return self.name


class Organization(UUIDPrimaryKeyModel, AddressMixin, Deactivatable, TimeStampedModel):
    """One hospital (tenant). Unlike Neuro_RPM's singleton Organization, MomCare
    is a B2B multi-tenant platform (blueprint §2) — many hospitals share this
    database, each as its own Organization row. Every tenant-owned model
    carries an ``organization`` FK (directly or via ``Location``), enforced by
    the scoping mixin in ``core.common.scoping`` and, per-app, Postgres RLS.

    ``status`` gates tenant access: self-registration creates a PENDING row and
    its members cannot authenticate until a platform admin approves it. This is
    separate from ``is_active`` (soft-deactivation) — a hospital can be rejected
    without ever having been active, or suspended long after approval.
    """

    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_SUSPENDED = "suspended"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending review"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_SUSPENDED, "Suspended"),
    ]

    name = models.CharField(max_length=255)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True,
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    review_note = models.TextField(
        blank=True,
        help_text="What the reviewer actually checked — registry consulted, date, callback outcome.",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="owned_organizations",
        null=True,
        blank=True,
    )
    logo = models.URLField(max_length=500, blank=True)
    # Evidence a platform admin checks before approving the application —
    # collected at onboarding (see RegisterSerializer). The number is
    # required and writable there; the image is a schema-only column for
    # now (blank=True) — its upload path is deliberately deferred, not
    # wired into onboarding or the profile endpoint yet.
    license_number = models.CharField(max_length=100, blank=True)
    license_image = models.FileField(
        upload_to="organization/licenses/%Y/%m/",
        storage=DatabaseStorage(),
        blank=True,
        null=True,
    )
    timezone = TimeZoneField(default="UTC")
    phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    established_date = models.DateField(null=True, blank=True)
    date_format = models.CharField(max_length=10, choices=DATE_FORMAT_CHOICES, default="MM-DD-YYYY")

    # This hospital's own risk-model confidence threshold. Below it a prediction
    # is still recorded, but flagged for a doctor to review.
    #
    # Null means "use the platform default" as a live state, rather than copying
    # 0.70 into every row — so raising the platform default later reaches every
    # hospital that never set its own, and a hospital that deliberately chose
    # 0.70 is still distinguishable from one that never chose at all.
    confidence_threshold = models.DecimalField(
        max_digits=4,
        decimal_places=3,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.000")), MaxValueValidator(Decimal("1.000"))],
        help_text=(
            "Model confidence below which an assessment is flagged for a doctor. "
            "Leave empty to follow the platform default."
        ),
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def can_authenticate(self) -> bool:
        """Members may sign in only once the hospital is approved and still active."""
        return self.status == self.STATUS_APPROVED and self.is_active

    @property
    def effective_confidence_threshold(self) -> Decimal:
        """This hospital's threshold, falling back to the platform default.

        Always read through this rather than the column: the column is null for
        every hospital that has not chosen one, which is most of them.
        """
        if self.confidence_threshold is not None:
            return self.confidence_threshold
        return settings.MOMCARE_DEFAULT_CONFIDENCE_THRESHOLD

    def set_review_status(self, status: str, *, by=None, note: str = "", notify: bool = True) -> None:
        """Record a platform-admin review decision, with who decided and when.

        Notifies the owner by default: an applicant who is told to wait for a
        decision has no other way of learning one was made. Pass
        ``notify=False`` for data migrations and backfills.
        """
        from django.utils import timezone  # noqa: PLC0415

        from momcare_platform.core.common.mail import (  # noqa: PLC0415
            send_application_approved,
            send_application_rejected,
        )

        previous = self.status
        self.status = status
        self.reviewed_at = timezone.now()
        self.reviewed_by = by
        if note:
            self.review_note = note
        self.save(
            update_fields=["status", "reviewed_at", "reviewed_by", "review_note", "updated_at"],
        )

        # An approved hospital needs somewhere to admit patients to: Patient
        # requires a Location, so without this the first enrolment would fail.
        if status == self.STATUS_APPROVED:
            from momcare_platform.core.locations.services import ensure_default_location  # noqa: PLC0415

            ensure_default_location(self)

        # Only on a genuine change, so re-running an action doesn't re-notify.
        if not (notify and self.owner and previous != status):
            return
        if status == self.STATUS_APPROVED:
            send_application_approved(self.owner, self)
        elif status == self.STATUS_REJECTED:
            send_application_rejected(self.owner, self, note=self.review_note)

    # ── Computed counts (no denormalization — always fresh) ───────────────────
    @property
    def region(self) -> str | None:
        """Which population the risk model should judge this hospital's patients as.

        Derived from ``country``, never stored — onboarding asks for a country
        and nothing else, so there is no second answer to contradict the first.
        Returns None for a country the model has no training data for, and the
        caller falls back to the clinical rules rather than guessing.
        """
        return regions.region_for_country(self.country_code)

    @property
    def region_display(self) -> str:
        return regions.region_label(self.region)

    @property
    def location_count(self) -> int:
        return self.locations.filter(is_active=True).count()

    @property
    def staff_count(self) -> int:
        from momcare_platform.core.staff.models import Staff  # noqa: PLC0415

        return Staff.objects.filter(is_active=True, user__organization=self).distinct().count()

    @property
    def patient_count(self) -> int:
        from momcare_platform.core.patients.models import Patient  # noqa: PLC0415

        # Counted through Location, not User: a patient need not have an app
        # account, and counting via ``user__organization`` silently reported
        # zero for every patient enrolled without one.
        return Patient.objects.filter(is_active=True, location__organization=self).count()


class ModuleRegistry(UUIDPrimaryKeyModel):
    """Which feature modules THIS hospital has activated.

    Per-organization, not global — module activation is a per-hospital
    subscription concept in a multi-tenant platform (see gating.py). No
    feature modules exist yet, so this table has no rows until the first
    module is registered and a hospital activates it.
    """

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.CASCADE,
        related_name="module_registrations",
    )
    module_key = models.CharField(max_length=50)
    display_name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=False)
    activated_on = models.DateTimeField(null=True, blank=True)
    config = models.JSONField(default=dict)

    class Meta:
        verbose_name = "Module"
        verbose_name_plural = "Modules"
        ordering = ["organization_id", "module_key"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "module_key"], name="unique_module_per_organization"),
        ]

    def __str__(self) -> str:
        status = "active" if self.is_active else "inactive"
        return f"{self.display_name} ({self.organization_id}, {status})"

    @classmethod
    def is_module_active(cls, module_key: str, organization_id) -> bool:
        return cls.objects.filter(module_key=module_key, organization_id=organization_id, is_active=True).exists()


class AuditLog(UUIDPrimaryKeyModel):
    """HIPAA-required access log — see core.common.middleware.AuditLogMiddleware."""

    ACTION_READ = "READ"
    ACTION_CREATE = "CREATE"
    ACTION_UPDATE = "UPDATE"
    ACTION_DELETE = "DELETE"
    ACTION_CHOICES = [
        (ACTION_READ, "Read"),
        (ACTION_CREATE, "Create"),
        (ACTION_UPDATE, "Update"),
        (ACTION_DELETE, "Delete"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="audit_logs",
    )
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    resource = models.CharField(max_length=100)
    resource_id = models.CharField(max_length=100)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    endpoint = models.CharField(max_length=255, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ("add", "view")
        ordering = ["-timestamp"]
        indexes = [models.Index(fields=["resource", "resource_id"])]

    def __str__(self) -> str:
        return f"{self.action} {self.resource}/{self.resource_id} at {self.timestamp}"


class OrganizationDeactivationRequest(UUIDPrimaryKeyModel, TimeStampedModel):
    """A hospital's own ask to close its account — the in-app alternative to
    contacting support directly, existing alongside it rather than replacing
    it. Deliberately a real, reviewable record (mirroring the shape of
    ``Organization``'s own review fields) rather than a bare boolean flag on
    ``Organization``: a platform admin needs to see *why*, and the row is
    what a future "platform admin" surface actually reviews and acts on.

    Approving one calls ``services.deactivate_organization()`` — the same
    function a platform admin's own manual deactivation already calls, so
    there is one behaviour to reason about regardless of which path reached
    it, not two.
    """

    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_DISMISSED = "dismissed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_DISMISSED, "Dismissed"),
    ]

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.CASCADE,
        related_name="deactivation_requests",
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="The hospital_admin who asked for this.",
    )
    reason = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True,
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="The platform admin who approved or dismissed this.",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # One live ask per hospital at a time — a second request while one
            # is already pending would just be the same question asked twice.
            models.UniqueConstraint(
                fields=["organization"],
                condition=models.Q(status="pending"),
                name="one_pending_deactivation_request_per_organization",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.organization.name} — {self.get_status_display()}"


class Notification(UUIDPrimaryKeyModel, TimeStampedModel):
    """A short-lived heads-up for hospital staff -- "something needs your
    attention," not a compliance record (that's ``AuditLog``) and not an
    email (deliberately none -- see ``organization.signals`` and the alert-
    email removal this project already went through once).

    ``notification_type`` is a plain string code rather than a table per
    event kind: the first and, as of this writing, only producer is a new
    ``PatientJoinRequest``, but the type column exists so a second producer
    is a new value here, not a schema change -- same reasoning as
    ``AuditLog.action``.
    """

    TYPE_PATIENT_JOIN_REQUEST = "patient_join_request"
    # Phase 5: a paired band sent no measurement for 4 hours. related_object_id
    # is the patient. Phase 7 replaces this org-wide feed with per-person ones.
    TYPE_DEVICE_OFFLINE = "device_offline"
    # Phase 6: she uploaded a lab report; related_object_id is the LabReview.
    TYPE_LAB_REVIEW_PENDING = "lab_review_pending"
    TYPE_CHOICES = [
        (TYPE_PATIENT_JOIN_REQUEST, "Patient join request"),
        (TYPE_DEVICE_OFFLINE, "Band sent no data"),
        (TYPE_LAB_REVIEW_PENDING, "Lab report to review"),
    ]

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    notification_type = models.CharField(max_length=50, choices=TYPE_CHOICES, db_index=True)
    message = models.CharField(max_length=255)
    # The id of whatever triggered this (e.g. a PatientJoinRequest) so the
    # frontend can deep-link to it. Deliberately not a real ForeignKey: the
    # target model differs per notification_type, and a notification must
    # survive its target being deleted (a withdrawn/decided join request is
    # still worth having been told about).
    related_object_id = models.UUIDField(null=True, blank=True)
    is_read = models.BooleanField(default=False, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "is_read", "-created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.organization.name} — {self.message}"

    def mark_read(self) -> None:
        if self.is_read:
            return
        from django.utils import timezone

        self.is_read = True
        self.read_at = timezone.now()
        self.save(update_fields=["is_read", "read_at", "updated_at"])
