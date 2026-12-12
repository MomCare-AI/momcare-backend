from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.utils import timezone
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
    # Phase 9: the licence scan itself, stored the way every other document is
    # (Phase 6 media: private storage, EXIF stripped, short-lived signed links).
    # ``license_image`` above is the never-wired legacy column; nothing writes
    # it, and it stays only so old rows keep their meaning. Replacing the scan
    # points here at the new asset and soft-deletes the old one.
    license_document = models.ForeignKey(
        "media.MediaAsset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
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

    def set_review_status(
        self,
        status: str,
        *,
        by=None,
        note: str = "",
        notify: bool = True,
        action: str = "",
    ) -> OrganizationDecision | None:
        """Record a review decision, with who decided, when and why.

        The low-level writer. It applies no transition rules: those, and the
        "a reason is required" rule, live in ``organization/review.py``
        (``decide``), which the platform-admin API and Django admin both call
        (Phase 9). This method is still what both end in, so the side effects
        below happen the same way whichever path made the decision:

        - the review stamp, and ``review_note`` set to *this* decision's note
          (even when blank: a stale reason from an earlier decision must never
          look like the reason for this one);
        - the default Location on approval;
        - on a genuine change only: one email to the owner and one append-only
          ``OrganizationDecision`` row. Re-applying the current status does
          neither, so re-running an action never re-notifies.

        Pass ``notify=False`` for data migrations and backfills. Returns the
        decision row, or None when the status did not change.
        """
        previous = self.status
        cleaned = (note or "").strip()
        self.status = status
        self.reviewed_at = timezone.now()
        self.reviewed_by = by
        self.review_note = cleaned
        self.save(
            update_fields=["status", "reviewed_at", "reviewed_by", "review_note", "updated_at"],
        )

        # An approved hospital needs somewhere to admit patients to: Patient
        # requires a Location, so without this the first enrolment would fail.
        if status == self.STATUS_APPROVED:
            from momcare_platform.core.locations.services import ensure_default_location  # noqa: PLC0415

            ensure_default_location(self)

        if previous == status:
            return None

        email_status = ""
        if notify and self.owner:
            outcome = self._notify_owner_of_decision(previous, status, cleaned)
            email_status = str(outcome) if outcome is not None else ""

        return OrganizationDecision.objects.create(
            organization=self,
            action=action or OrganizationDecision.ACTION_STATUS_CHANGE,
            from_status=previous,
            to_status=status,
            decided_by=by if getattr(by, "pk", None) else None,
            decided_by_email=getattr(by, "email", "") or "",
            note=cleaned,
            email_status=email_status,
        )

    def _notify_owner_of_decision(self, previous: str, status: str, note: str):
        """One email per genuine change (Phase 9 adds suspension and
        reactivation; a hospital that loses access mid-day must be told why,
        not discover it at the sign-in screen). Returns the ``EmailOutcome``,
        or None when this change has no email (back to pending)."""
        from momcare_platform.core.common import mail  # noqa: PLC0415

        if status == self.STATUS_APPROVED and previous == self.STATUS_SUSPENDED:
            return mail.send_hospital_reactivated(self.owner, self, note=note)
        if status == self.STATUS_APPROVED:
            return mail.send_application_approved(self.owner, self)
        if status == self.STATUS_REJECTED:
            return mail.send_application_rejected(self.owner, self, note=note)
        if status == self.STATUS_SUSPENDED:
            return mail.send_hospital_suspended(self.owner, self, note=note)
        return None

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


class AppendOnlyModel(models.Model):
    """A row that is written once and never changed or removed.

    The ORM half of the guarantee: ``save()`` on an existing row and
    ``delete()`` raise. The database half is a trigger (see the migration that
    creates each table) that refuses UPDATE and DELETE outright, so a queryset
    ``.update()``, a raw query or a future admin form cannot get round it.
    """

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            msg = f"{type(self).__name__} is append-only; write a new row instead."
            raise RuntimeError(msg)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        msg = f"{type(self).__name__} is append-only and is never deleted."
        raise RuntimeError(msg)


class OrganizationDecision(UUIDPrimaryKeyModel, AppendOnlyModel):
    """One review decision on one hospital: from which status to which, by
    whom, when and why (Phase 9).

    Before this table only the latest decision existed (``reviewed_by``,
    ``reviewed_at`` and ``review_note`` on ``Organization``), so a reject
    followed by an approve erased the record of the rejection. Now every
    genuine change appends a row here, written by
    ``Organization.set_review_status`` whichever path decided. Tenant data
    (RLS on ``organization_id``), though only the platform admin reads it.

    ``decided_by_email`` is a copy taken at the time, so the history still says
    who decided if that account is later renamed.
    """

    ACTION_APPROVE = "approve"
    ACTION_REJECT = "reject"
    ACTION_SUSPEND = "suspend"
    ACTION_REACTIVATE = "reactivate"
    # A status written without going through the review rules: data fixes and
    # older code paths. Kept distinct so the history never pretends a rule ran.
    ACTION_STATUS_CHANGE = "status_change"
    ACTION_CHOICES = [
        (ACTION_APPROVE, "Approved"),
        (ACTION_REJECT, "Rejected"),
        (ACTION_SUSPEND, "Suspended"),
        (ACTION_REACTIVATE, "Reactivated"),
        (ACTION_STATUS_CHANGE, "Status changed"),
    ]

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        related_name="decisions",
    )
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    from_status = models.CharField(max_length=20, choices=Organization.STATUS_CHOICES)
    to_status = models.CharField(max_length=20, choices=Organization.STATUS_CHOICES)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    decided_by_email = models.CharField(max_length=254, blank=True)
    note = models.TextField(blank=True)
    # What became of the owner's email: sent / queued / failed, or blank when
    # none was due (notify=False, no owner, or a change with no email).
    email_status = models.CharField(max_length=10, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        default_permissions = ("add", "view")

    def __str__(self) -> str:
        return f"{self.organization_id}: {self.from_status} -> {self.to_status}"


class ModuleRegistry(UUIDPrimaryKeyModel):
    """A hospital's feature switch (Phase 16, design X6; see
    ``core/organization/features.py`` for the catalogue).

    **No row = on.** A row with ``is_active=False`` switches ``module_key``
    off for this hospital; switching it back on keeps the row with
    ``is_active=True`` (the history is in ``PlatformAuditLog``). Before Phase 16
    a missing row read as *off* and nothing used the table; the semantics were
    turned round so the live portal keeps every feature without a data
    migration. Only the platform admin writes rows (``features`` service via
    the console); RLS on ``organization_id`` since ``organization.0043``.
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
    # Phase 16: why and by whom it was last switched, shown to the hospital.
    reason = models.CharField(max_length=500, blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    changed_at = models.DateTimeField(null=True, blank=True)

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

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from momcare_platform.core.organization.features import clear_cache  # noqa: PLC0415

        # Now and again after commit: a request in between cached the old switch.
        organization_id = self.organization_id
        clear_cache(organization_id)
        transaction.on_commit(lambda: clear_cache(organization_id))

    @classmethod
    def is_module_active(cls, module_key: str, organization_id) -> bool:
        """Kept for old callers: the Phase 16 semantics (absent row = on)."""
        from momcare_platform.core.organization.features import is_enabled  # noqa: PLC0415

        return is_enabled(module_key, organization_id)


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
