"""Continuous monitoring — devices and the readings they produce.

This is the layer that turns MomCare from a record system into a monitoring
one. Readings attach to a **pregnancy**, never directly to a patient: a heart
rate of 110 is unremarkable at 12 weeks and worth attention at 38, so a reading
without its gestational context cannot be interpreted.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _

from momcare_platform.core.common.fields import DerivedTenantForeignKey
from momcare_platform.core.common.models import Deactivatable, TimeStampedModel, UUIDPrimaryKeyModel
from momcare_platform.core.common.validators import GLUCOSE_CONTEXT_CHOICES


class DeviceModel(UUIDPrimaryKeyModel, Deactivatable, TimeStampedModel):
    """A band make and model in the platform's catalogue (Phase 5, MC-005).

    Maintained by the platform admin, read by every hospital: it is reference
    data about hardware, not anyone's patients, so it has no organization and
    no row-level security (like the geo tables).

    ``clinically_validated`` is the platform admin's statement that this model
    has published validation for the vitals it reports. A band whose model is
    missing, inactive or not validated can still pair -- withholding data from
    the women least able to buy a validated band would be worse -- but every
    reading it produces carries ``unverified_device=True`` and the app shows a
    warning.
    """

    VITAL_HEART_RATE = "heart_rate"
    VITAL_SPO2 = "spo2"
    VITAL_TEMPERATURE = "temperature"
    VITAL_RESPIRATORY_RATE = "respiratory_rate"
    VITAL_BLOOD_PRESSURE = "blood_pressure"
    VITAL_STRESS = "stress"
    VITAL_ACTIVITY = "activity"
    VITAL_STEPS = "steps"
    VITAL_SLEEP = "sleep"
    VITAL_CHOICES = [
        (VITAL_HEART_RATE, "Heart rate"),
        (VITAL_SPO2, "SpO2"),
        (VITAL_TEMPERATURE, "Temperature"),
        (VITAL_RESPIRATORY_RATE, "Respiratory rate"),
        (VITAL_BLOOD_PRESSURE, "Blood pressure"),
        (VITAL_STRESS, "Stress score"),
        (VITAL_ACTIVITY, "Activity score"),
        (VITAL_STEPS, "Steps"),
        (VITAL_SLEEP, "Sleep"),
    ]

    manufacturer = models.CharField(max_length=100)
    model_name = models.CharField(max_length=100)
    # A list of VITAL_CHOICES codes. JSON rather than a join table: it is a
    # short, fixed vocabulary read as a whole, never queried by member.
    vitals_supported = models.JSONField(default=list, blank=True)
    # Phase 15: kept in step by ``vitals/approvals.py`` -- true while at least
    # one evidence-backed ``DeviceModelValidation`` is active. The API never
    # takes it as input (a validated flag without linked evidence is what the
    # approved-model process exists to prevent). Rows marked validated by hand
    # before Phase 15 keep their meaning (``validated_firmware`` empty = any
    # firmware) until an admin revokes them.
    clinically_validated = models.BooleanField(default=False)
    # The exact firmware versions an active validation covers. Exact strings,
    # not ranges: evidence is about the version that was tested, and a range
    # would vouch for versions nobody measured.
    validated_firmware = models.JSONField(default=list, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["manufacturer", "model_name"]
        constraints = [
            models.UniqueConstraint(
                Lower("manufacturer"),
                Lower("model_name"),
                name="unique_device_model_name",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.manufacturer} {self.model_name}"

    @property
    def is_approved(self) -> bool:
        """Readings from this model count as verified (firmware permitting)."""
        return self.is_active and self.clinically_validated

    def firmware_is_validated(self, firmware: str) -> bool:
        """Phase 15: a model whose validation names firmware versions vouches
        only for those; a pre-Phase-15 entry with no list vouches for any."""
        if not self.validated_firmware:
            return True
        return (firmware or "").strip() in self.validated_firmware


class DeviceModelValidation(UUIDPrimaryKeyModel):
    """The evidence behind "this band model, on this firmware, is validated"
    (Phase 15, the approved-model list).

    Platform reference data like ``DeviceModel`` (no hospital, no RLS). Written
    only by ``vitals/approvals.py``, which refuses a validation without
    evidence: either the platform's own cuff-calibration report for exactly
    this model and firmware, frozen here at the moment it passed, or a
    published validation study named in ``evidence_reference``. Never edited;
    a validation is *revoked* (with a reason) and a new one created.
    """

    EVIDENCE_CALIBRATION_REPORT = "calibration_report"
    EVIDENCE_PUBLISHED_STUDY = "published_study"
    EVIDENCE_CHOICES = [
        (EVIDENCE_CALIBRATION_REPORT, "MomCare cuff-calibration report (passed)"),
        (EVIDENCE_PUBLISHED_STUDY, "Published validation study"),
    ]

    device_model = models.ForeignKey(DeviceModel, on_delete=models.PROTECT, related_name="validations")
    firmware_version = models.CharField(max_length=64)
    evidence_kind = models.CharField(max_length=30, choices=EVIDENCE_CHOICES)
    # A citation (authors, journal, year, DOI) or the report's identifier.
    evidence_reference = models.CharField(max_length=500, blank=True)
    # The calibration report as it stood when the validation was granted:
    # aggregate statistics and counts only, never a patient or hospital id.
    evidence_summary = models.JSONField(default=dict, blank=True)
    vitals_covered = models.JSONField(default=list, blank=True)
    note = models.TextField(blank=True)
    validated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    validated_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    revoke_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-validated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["device_model", "firmware_version"],
                condition=models.Q(revoked_at__isnull=True),
                name="one_active_validation_per_model_firmware",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.device_model} firmware {self.firmware_version} ({self.evidence_kind})"

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None


class Device(UUIDPrimaryKeyModel, Deactivatable, TimeStampedModel):
    """A wearable band, and who is currently wearing it.

    The assignment is what lets an incoming reading resolve to a patient: the
    band knows its own serial, not whose wrist it is on. Assignment is to a
    **pregnancy** rather than a patient, so a band reissued for a later
    pregnancy does not silently attach new readings to the old episode.

    ``acquisition`` records how the mother came by it. MomCare targets
    resource-constrained settings, so a device may be sold, subsidised, or lent
    by the hospital for the high-risk weeks and reclaimed afterwards — a model
    that only supports purchase would exclude the women most at risk.
    """

    STATUS_IN_STOCK = "in_stock"
    STATUS_ASSIGNED = "assigned"
    STATUS_RETURNED = "returned"
    STATUS_FAULTY = "faulty"
    STATUS_LOST = "lost"
    STATUS_CHOICES = [
        (STATUS_IN_STOCK, "In stock"),
        (STATUS_ASSIGNED, "Assigned"),
        (STATUS_RETURNED, "Returned"),
        (STATUS_FAULTY, "Faulty"),
        (STATUS_LOST, "Lost"),
    ]

    ACQUISITION_SOLD = "sold"
    ACQUISITION_LOANED = "loaned"
    ACQUISITION_SUBSIDISED = "subsidised"
    ACQUISITION_CHOICES = [
        (ACQUISITION_SOLD, "Sold"),
        (ACQUISITION_LOANED, "Loaned by the hospital"),
        (ACQUISITION_SUBSIDISED, "Subsidised"),
    ]

    serial_number = models.CharField(max_length=64, unique=True, db_index=True)
    # The owning hospital. Null only for an NGO-owned band (Phase 10A): exactly
    # one of ``organization`` / ``owner_ngo`` is set (check constraint below).
    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="devices",
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_IN_STOCK, db_index=True)

    assigned_pregnancy = models.ForeignKey(
        "patients.Pregnancy",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="devices",
    )
    assigned_at = models.DateTimeField(null=True, blank=True)
    acquisition = models.CharField(max_length=20, choices=ACQUISITION_CHOICES, blank=True)
    notes = models.TextField(blank=True)

    # ── Phase 5: the band itself ──────────────────────────────────────────
    # Ownership: ``organization`` is the owner (the hospital that registered
    # the band). Phase 10A adds NGO-owned bands; see the Phase 5 design doc
    # for how that slots in without touching this table's hospital RLS.
    CONNECTION_CONNECTED = "connected"
    CONNECTION_DISCONNECTED = "disconnected"
    CONNECTION_UNKNOWN = "unknown"
    CONNECTION_CHOICES = [
        (CONNECTION_CONNECTED, "Connected"),
        (CONNECTION_DISCONNECTED, "Disconnected"),
        (CONNECTION_UNKNOWN, "Unknown"),
    ]

    model = models.ForeignKey(
        DeviceModel,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="devices",
    )
    # When her app claimed the band (POST /api/my-device/pair/). Uploads are
    # refused until it is set: the hospital handing a band over is not proof
    # that her phone is the one talking to it.
    paired_at = models.DateTimeField(null=True, blank=True)
    # Anything at all from the band (a status ping or a window).
    last_seen_at = models.DateTimeField(null=True, blank=True)
    # The end of the newest window that carried a measurement -- what the
    # "no data for 4 hours" check reads. A ping proves the band is on, not
    # that it is measuring her.
    last_data_at = models.DateTimeField(null=True, blank=True)
    battery_pct = models.PositiveSmallIntegerField(null=True, blank=True)
    firmware = models.CharField(max_length=64, blank=True)
    # Phase 15: what her app reports about the band and itself (on pair,
    # status pings and window uploads). A change opens a ``version_changed``
    # DeviceEvent, so "which firmware was this band on, when" is answerable.
    hardware_version = models.CharField(max_length=64, blank=True)
    app_version = models.CharField(max_length=64, blank=True)
    versions_reported_at = models.DateTimeField(null=True, blank=True)
    connection_status = models.CharField(
        max_length=20,
        choices=CONNECTION_CHOICES,
        default=CONNECTION_UNKNOWN,
    )

    # ── Phase 10A: NGO-owned bands (D18: one owner, a hospital or an NGO) ──
    # ``status`` above stays the *clinical* state (on a pregnancy or not); an
    # NGO band also has its programme state, ``ngo_status``, which the NGO
    # manages (stock, on loan, recall, return, retirement). The NGO sees only
    # battery and last sync -- never a reading: readings, risk and alerts keep
    # their hospital-only policies, and the NGO session never sets the
    # hospital variable.
    NGO_IN_STOCK = "in_stock"
    NGO_DEPLOYED = "deployed"
    NGO_RECALL_PENDING = "recall_pending"
    NGO_RETURNED = "returned"
    NGO_RETIRED = "retired"
    NGO_STATUS_CHOICES = [
        (NGO_IN_STOCK, "In stock"),
        (NGO_DEPLOYED, "Deployed (on loan)"),
        (NGO_RECALL_PENDING, "Recall requested"),
        (NGO_RETURNED, "Returned"),
        (NGO_RETIRED, "Retired"),
    ]
    owner_ngo = models.ForeignKey(
        "ngo.Ngo",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="bands",
    )
    ngo_batch = models.CharField(max_length=40, blank=True)
    ngo_status = models.CharField(max_length=20, choices=NGO_STATUS_CHOICES, blank=True, db_index=True)
    # A hospital an NGO band is lent to (a hospital loan): that hospital sees
    # the band and may put it on its own patients' pregnancies.
    loaned_organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="borrowed_devices",
    )

    class Meta:
        ordering = ["serial_number"]
        indexes = [
            models.Index(fields=["organization", "status"]),
            models.Index(fields=["owner_ngo", "ngo_status"]),
        ]
        constraints = [
            # A band cannot be on two wrists. Only assigned devices are
            # constrained; many can sit in stock unassigned.
            models.UniqueConstraint(
                fields=["assigned_pregnancy"],
                condition=models.Q(status="assigned"),
                name="one_active_device_per_pregnancy",
            ),
            # Phase 10A (D18): exactly one owner -- a hospital or an NGO.
            models.CheckConstraint(
                condition=(
                    models.Q(organization__isnull=False, owner_ngo__isnull=True)
                    | models.Q(organization__isnull=True, owner_ngo__isnull=False)
                ),
                name="device_one_owner",
            ),
            # The programme state belongs to NGO bands only, and every NGO band has one.
            models.CheckConstraint(
                condition=(
                    models.Q(owner_ngo__isnull=True, ngo_status="")
                    | (models.Q(owner_ngo__isnull=False) & ~models.Q(ngo_status=""))
                ),
                name="device_ngo_status_for_ngo_bands",
            ),
        ]

    @property
    def is_ngo_owned(self) -> bool:
        return self.owner_ngo_id is not None

    @property
    def wearer_organization_id(self):
        """The hospital whose pregnancy wears this band, if any."""
        pregnancy = self.assigned_pregnancy
        return pregnancy.patient.location.organization_id if pregnancy is not None else None

    @property
    def event_organization_id(self):
        """Which hospital a DeviceEvent of this band belongs to: the owner, or
        for an NGO band the wearer's (else the borrowing) hospital."""
        return self.organization_id or self.wearer_organization_id or self.loaned_organization_id

    def __str__(self) -> str:
        if self.assigned_pregnancy:
            return f"{self.serial_number} → {self.assigned_pregnancy.patient.full_name}"
        return f"{self.serial_number} ({self.get_status_display()})"

    @property
    def is_assigned(self) -> bool:
        return self.status == self.STATUS_ASSIGNED and self.assigned_pregnancy_id is not None

    UNVERIFIED_NO_MODEL = "no_model"
    UNVERIFIED_MODEL_RETIRED = "model_retired"
    UNVERIFIED_MODEL_NOT_VALIDATED = "model_not_validated"
    UNVERIFIED_FIRMWARE_NOT_VALIDATED = "firmware_not_validated"

    @property
    def unverified_reason(self) -> str | None:
        """Why readings from this band carry ``unverified_device`` (None = verified)."""
        if self.model is None:
            return self.UNVERIFIED_NO_MODEL
        if not self.model.is_active:
            return self.UNVERIFIED_MODEL_RETIRED
        if not self.model.clinically_validated:
            return self.UNVERIFIED_MODEL_NOT_VALIDATED
        if not self.model.firmware_is_validated(self.firmware):
            return self.UNVERIFIED_FIRMWARE_NOT_VALIDATED
        return None

    @property
    def is_verified(self) -> bool:
        """False when the model is unknown, retired or not clinically validated,
        or (Phase 15) the band runs firmware its model's validation does not cover."""
        return self.unverified_reason is None

    @property
    def is_paired(self) -> bool:
        return self.is_assigned and self.paired_at is not None


class DeviceEvent(UUIDPrimaryKeyModel):
    """Append-only history of a band's life, and the notices her app shows.

    Every pairing, unpairing and staff status change is one row, so "who had
    this band, and when did it go missing" is answerable afterwards. Two event
    types are also **notices** for her app (``GET /api/my-device/`` lists the
    unresolved ones): ``low_battery`` and ``offline``. A notice is resolved
    (``resolved_at``) when the condition clears, never deleted.

    Phase 7: the open notice stays here (it is the *condition*, resolved when
    it clears, and what ``my-device`` lists); opening one also sends her a
    ``Notification`` (her feed), and "offline" one to her care team.
    ``organization`` is the band owner's and is the RLS path.
    """

    TYPE_PAIRED = "paired"
    TYPE_UNPAIRED = "unpaired"
    TYPE_STATUS_CHANGED = "status_changed"
    TYPE_LOW_BATTERY = "low_battery"
    TYPE_OFFLINE = "offline"
    # Phase 15: her app reported a different firmware / hardware / app version.
    TYPE_VERSION_CHANGED = "version_changed"
    TYPE_CHOICES = [
        (TYPE_PAIRED, "Paired"),
        (TYPE_UNPAIRED, "Unpaired"),
        (TYPE_STATUS_CHANGED, "Status changed"),
        (TYPE_LOW_BATTERY, "Low battery"),
        (TYPE_OFFLINE, "No data"),
        (TYPE_VERSION_CHANGED, "Version changed"),
    ]
    NOTICE_TYPES = (TYPE_LOW_BATTERY, TYPE_OFFLINE)

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        related_name="device_events",
    )
    device = models.ForeignKey(Device, on_delete=models.PROTECT, related_name="events")
    pregnancy = models.ForeignKey(
        "patients.Pregnancy",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="device_events",
    )
    event_type = models.CharField(max_length=20, choices=TYPE_CHOICES, db_index=True)
    # Worded for whoever reads it (her, for a notice); no clinical values.
    message = models.CharField(max_length=255, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["device", "event_type", "resolved_at"])]

    def __str__(self) -> str:
        return f"{self.device_id} {self.event_type} at {self.created_at:%Y-%m-%d %H:%M}"


class VitalReading(UUIDPrimaryKeyModel):
    """One reading event, at one moment, for one pregnancy — wide format.

    One row per check-in, not one row per measurement type: the band reports
    blood pressure, heart rate, temperature, stress, and activity together at
    the same moment, so splitting them across separate rows would only imply
    an asynchrony that does not exist here.

    ``hemoglobin`` and ``blood_glucose`` are the exception — they do not come
    from the band. Hemoglobin arrives from a lab report roughly monthly and is
    carried forward unchanged across many rows until the next test; blood
    glucose may arrive on its own, faster schedule. Both are simply null on a
    row where nothing new is known, same as any field can be.

    Every vital is nullable for the same reason: a row records whatever was
    actually known at that moment, never a guessed or carried-over value
    presented as fresh — the categorisation and scoring layers already treat
    a missing vital as "unknown", not as normal, and this must stay true here.

    Temperature is stored in Fahrenheit throughout, matching the trained model
    and every clinical category threshold — never Celsius.

    Deliberately not TimeStamped or Deactivatable. A reading is an observation
    of something that happened at ``recorded_at``; there is no meaningful
    "updated" and it is never deleted. Corrections are new readings.

    ``source`` is never inferred from ``device`` being set — a band can be
    assigned to a pregnancy while a nurse still types a separate manual
    measurement in by hand, so the two questions ("is a band assigned" and
    "did these particular numbers come from it") are independent. The caller
    declares it explicitly on every write.
    """

    SOURCE_DEVICE = "device"
    SOURCE_MANUAL = "manual"
    # Phase 6: written only by a clinician's Verify of a lab review
    # (labs.services.verify); recorded_at is the sample's collection date.
    SOURCE_LAB_REPORT = "lab_report"
    SOURCE_CHOICES = [
        (SOURCE_DEVICE, "Device"),
        (SOURCE_MANUAL, "Manual entry"),
        (SOURCE_LAB_REPORT, "Verified lab report"),
    ]
    # What a person may declare on the manual reading endpoint: a lab-report
    # reading only ever comes from a verified lab review.
    MANUAL_ENTRY_SOURCES = [(SOURCE_DEVICE, "Device"), (SOURCE_MANUAL, "Manual entry")]

    pregnancy = models.ForeignKey(
        "patients.Pregnancy",
        on_delete=models.PROTECT,
        related_name="readings",
    )
    # Phase 13: the hospital, copied by the database (trigger) so the RLS
    # policy reads one column instead of joining pregnancy -> patient ->
    # location. Never written by the application; see DerivedTenantForeignKey.
    organization = DerivedTenantForeignKey(
        "organization.Organization",
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        db_index=False,  # the composite index below leads with it
        editable=False,
        related_name="+",
    )

    # The 9 vitals the risk model trains and predicts on. All nullable —
    # a reading event does not have to carry every vital every time.
    age = models.PositiveSmallIntegerField(null=True, blank=True)
    systolic_bp = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    diastolic_bp = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    heart_rate = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    body_temp_f = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    hemoglobin = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    blood_glucose = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    stress_score = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    phys_activity_score = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)

    # Phase 3: checked by the guideline safety net, not fed to the model (the
    # model was trained on the nine above and is not retrained here).
    spo2 = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    respiratory_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    # When the glucose sample was taken -- the safety net's glucose bands
    # depend on it. Blank when this row has no glucose value; "unknown" when it
    # has one but nobody said, which is scored with the random bands.
    glucose_context = models.CharField(max_length=20, choices=GLUCOSE_CONTEXT_CHOICES, blank=True)

    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, db_index=True)
    recorded_at = models.DateTimeField(_("recorded at"), db_index=True)
    device = models.ForeignKey(
        "monitoring.Device",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="readings",
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_readings",
        help_text="The staff member whose session submitted this reading.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    # ── Phase 5: band windows (source=device) ──────────────────────────────
    # One row summarises one 300-second window; ``recorded_at`` is its end.
    # Null on manual readings.
    QUALITY_COMPLETE = "complete"
    QUALITY_PARTIAL = "partial"
    QUALITY_INSUFFICIENT = "insufficient"
    QUALITY_EMPTY = "empty"
    QUALITY_CHOICES = [
        (QUALITY_COMPLETE, "Every streamed vital had enough samples"),
        (QUALITY_PARTIAL, "Some streamed vitals had too few samples"),
        (QUALITY_INSUFFICIENT, "No streamed vital had enough samples"),
        (QUALITY_EMPTY, "Nothing usable in the window"),
    ]
    window_start = models.DateTimeField(null=True, blank=True)
    window_end = models.DateTimeField(null=True, blank=True)
    # {vital: {received, usable, implausible, used}} plus bp/score counts.
    sample_counts = models.JSONField(default=dict, blank=True)
    window_quality = models.CharField(max_length=20, choices=QUALITY_CHOICES, blank=True)
    # The band's model is unknown, retired or not clinically validated (MC-005).
    unverified_device = models.BooleanField(default=False)
    # Phase 15: the firmware the band reported when this window arrived, so a
    # calibration or a window-rule measurement can be grouped by version.
    device_firmware = models.CharField(max_length=64, blank=True)
    # Shown to her and the care team; not risk inputs (MC-006).
    steps = models.PositiveIntegerField(null=True, blank=True)
    sleep_minutes = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["-recorded_at"]
        indexes = [
            # Every clinical query is "this pregnancy, most recent first".
            models.Index(fields=["pregnancy", "-recorded_at"]),
            # Phase 13: hospital-wide reads by time (reports, KPIs); also
            # serves the RLS column.
            models.Index(fields=["organization", "-recorded_at"], name="reading_org_recorded"),
        ]
        constraints = [
            # Idempotent uploads: a phone that retries after a dropped
            # connection, or re-sends its offline buffer, can never store the
            # same window twice -- even when two requests race.
            models.UniqueConstraint(
                fields=["device", "window_start"],
                condition=models.Q(window_start__isnull=False),
                name="one_reading_per_device_window",
            ),
        ]

    def __str__(self) -> str:
        return f"Reading for {self.pregnancy_id} at {self.recorded_at:%Y-%m-%d %H:%M}"


class RiskAssessment(UUIDPrimaryKeyModel):
    """A judgement about one pregnancy at one reading.

    One row per reading, unconditionally (27 Sep 2026; still true after
    Phase 3, decision D17). ``level_changed`` marks the rows where the final
    level moved -- those are what the review queue and "Unseen Readings" show.

    Phase 3: ``final_risk_level`` is the higher of the model's level (after
    the Africa+Medium rule, kept in ``model_level``) and the guideline safety
    net's (``safety_net_level``); ``final_source`` says which produced it.

    ``risk_level`` is exactly the model's 3-class scale — Low/Medium/High —
    and nothing else, including the emergency rules engine: a rule-detected
    emergency escalates urgency (see ``flagged_for_review`` and the alert-tier
    timing it drives), it never invents a 4th risk level the model cannot
    itself produce.

    ``confirmed_risk_level`` is a doctor's own recorded answer, kept separate
    from ``risk_level`` rather than overwriting it — the original automated
    judgement is never erased, even when it turns out to be wrong.
    ``review_status`` is the triage state — pending (default, and the common
    permanent case for most assessments), reviewed, or escalated — matching
    Neuro_RPM's own ``PatientReading.ReviewStatus`` naming exactly (renamed
    25 Sep 2026 from unreviewed/confirmed/corrected, which encoded a
    different fact: whether the doctor agreed with the model, not how urgent
    the case is). That "did they agree" fact isn't lost — it's still fully
    recoverable by comparing ``confirmed_risk_level`` to ``final_risk_level``
    whenever the former is set — it's just no longer what the status name
    itself encodes. Which of the two terminal states an assessment lands in
    is chosen by which action the clinician calls (``review`` or
    ``escalate``), not derived from that comparison.
    """

    LEVEL_LOW = "low"
    LEVEL_MEDIUM = "medium"
    LEVEL_HIGH = "high"
    LEVEL_CHOICES = [
        (LEVEL_LOW, "Low"),
        (LEVEL_MEDIUM, "Medium"),
        (LEVEL_HIGH, "High"),
    ]

    REVIEW_PENDING = "pending"
    REVIEW_REVIEWED = "reviewed"
    REVIEW_ESCALATED = "escalated"
    REVIEW_STATUS_CHOICES = [
        (REVIEW_PENDING, "Pending"),
        (REVIEW_REVIEWED, "Reviewed"),
        (REVIEW_ESCALATED, "Escalated"),
    ]

    pregnancy = models.ForeignKey(
        "patients.Pregnancy",
        on_delete=models.PROTECT,
        related_name="risk_assessments",
    )
    # Phase 13: copied by the database, like VitalReading.organization.
    organization = DerivedTenantForeignKey(
        "organization.Organization",
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        db_index=False,  # the composite index below leads with it
        editable=False,
        related_name="+",
    )
    # The exact reading this judgement was computed from — lets a single
    # query return the assessment and the vitals behind it together, instead
    # of digging a reading_id out of `findings` and querying again. Nullable
    # only because a stale-readings finding can fire with no reading at all.
    reading = models.ForeignKey(
        "monitoring.VitalReading",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="risk_assessments",
    )
    # The model's raw answer. Blank only when the model could not score at all
    # (every one of its inputs missing) and the safety net alone produced the
    # final level.
    risk_level = models.CharField(max_length=20, choices=LEVEL_CHOICES, blank=True, db_index=True)
    # What is actually acted on. Equal to risk_level until an escalation rule
    # overrides it (e.g. a low-confidence or region-specific rule bumping a
    # Medium up) — those rules read the trained model's confidence, so until
    # that model lands this always equals risk_level. Kept separate from
    # risk_level so the model's raw answer is never silently overwritten.
    final_risk_level = models.CharField(max_length=20, choices=LEVEL_CHOICES, db_index=True)

    CATEGORY_FIELDS = (
        "bp_category",
        "heart_rate_category",
        "temperature_category",
        "glucose_category",
        "hemoglobin_category",
    )
    # The clinical label for each raw vital on the linked reading — "Stage 2",
    # "Mild Anemia" — computed alongside risk_level, not a verdict on their
    # own. Blank, never guessed, when the corresponding vital is null. The
    # wording of the scoring day: anything shown uses ``current_categories()``.
    bp_category = models.CharField(max_length=32, blank=True)
    heart_rate_category = models.CharField(max_length=32, blank=True)
    temperature_category = models.CharField(max_length=32, blank=True)
    glucose_category = models.CharField(max_length=32, blank=True)
    hemoglobin_category = models.CharField(max_length=32, blank=True)

    # The model's probability for its own answer. Null when the model could not
    # score; ``final_source`` says which side produced the final level.
    confidence = models.DecimalField(max_digits=4, decimal_places=3, null=True, blank=True)

    assessed_at = models.DateTimeField(auto_now_add=True, db_index=True)
    # What the previous risk_level was, so a transition reads on its own.
    previous_risk_level = models.CharField(max_length=20, choices=LEVEL_CHOICES, blank=True)

    # Set whenever this assessment was flagged for review — either the
    # confidence-threshold check, or the Africa+Medium rule (once wired in).
    # Separate from verified_at/by below: this records whether the flag was
    # raised at all, not whether it was later reviewed. Generic on purpose —
    # whoever ends up notified (doctor, nurse, care manager) depends on the
    # alert-escalation tier, not on this field.
    flagged_for_review = models.BooleanField(default=False)

    # The doctor's real, confirmed answer — never overwrites risk_level.
    confirmed_risk_level = models.CharField(max_length=20, choices=LEVEL_CHOICES, blank=True)
    # Set only together with confirmed_risk_level, by the same action — there
    # is no "seen but not confirmed" state. Which terminal value this lands
    # on (reviewed vs. escalated) is chosen by which action the clinician
    # calls, not derived from comparing confirmed_risk_level to
    # final_risk_level (see the class docstring).
    review_status = models.CharField(
        max_length=20,
        choices=REVIEW_STATUS_CHOICES,
        default=REVIEW_PENDING,
        db_index=True,
    )

    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_assessments",
    )

    # ── Phase 3: model plus safety net ──────────────────────────────────────
    SOURCE_MODEL = "model"
    SOURCE_SAFETY_NET = "safety_net"
    SOURCE_BOTH = "both"
    FINAL_SOURCE_CHOICES = [
        (SOURCE_MODEL, "Model"),
        (SOURCE_SAFETY_NET, "Safety net"),
        (SOURCE_BOTH, "Model and safety net"),
    ]
    COMPLETENESS_CHOICES = [
        ("complete", "Complete"),
        ("partial", "Partial"),
        ("none", "Nothing checkable"),
    ]

    # The model's level after the Africa+Medium rule -- what the model side of
    # the fusion contributed. Blank when the model could not score.
    model_level = models.CharField(max_length=20, choices=LEVEL_CHOICES, blank=True)
    # The guideline safety net's overall level; blank when it had nothing to
    # check (never "low" for an empty reading).
    safety_net_level = models.CharField(max_length=20, choices=LEVEL_CHOICES, blank=True)
    # [{metric, label, value, unit, band, level, rule, source, carried_forward, ...}]
    # for every metric outside its normal range -- what makes a High name its reading.
    safety_net_reasons = models.JSONField(default=list, blank=True)
    # {metric: {value, unit, level, band, normal_min, normal_max, bound_source}}
    safety_net_metrics = models.JSONField(default=dict, blank=True)
    final_source = models.CharField(max_length=20, choices=FINAL_SOURCE_CHOICES, blank=True)
    # The effective normal ranges in force when this was scored, so a later
    # bound change never rewrites why an old reading was judged as it was.
    bounds_snapshot = models.JSONField(default=dict, blank=True)
    completeness = models.CharField(max_length=10, choices=COMPLETENESS_CHOICES, blank=True)
    missing_metrics = models.JSONField(default=list, blank=True)
    # What actually went in beyond this reading's own values: carried-forward
    # hemoglobin/glucose (value, measured_at, reading id) and where age came from.
    inputs_used = models.JSONField(default=dict, blank=True)
    # final_risk_level differs from the level standing just before this
    # reading. The review queue lists only these (D17); every row is still kept.
    # The engine always sets it; the default is True so a row whose history is
    # unknown is shown for review rather than silently hidden.
    level_changed = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["-assessed_at"]
        indexes = [
            models.Index(fields=["pregnancy", "-assessed_at"]),
            models.Index(fields=["risk_level", "-assessed_at"]),
            models.Index(fields=["organization", "-assessed_at"], name="assessment_org_assessed"),
        ]

    def current_categories(self) -> dict[str, str]:
        """The five vital labels by today's rules, worked out from the reading.

        The stored ``*_category`` columns are the wording of the day the
        reading was scored and are never rewritten. Until 21 Dec 2026 that
        wording called every glucose below 100 "Normal", so a stored label may
        reassure about a dangerous value: **show these, never the columns.**
        Uses what the scoring used: the reading, and the haemoglobin or glucose
        carried forward to it. Without a reading nothing can be recomputed and
        the stored labels stand.
        """
        from momcare_model import clinical_categories  # noqa: PLC0415
        from momcare_platform.core.common.obstetrics import calculate_gestational_age  # noqa: PLC0415

        reading = self.reading
        if reading is None:
            return {field: getattr(self, field) for field in self.CATEGORY_FIELDS}
        inputs = self.inputs_used or {}
        values = {
            field: getattr(reading, field)
            for field in ("systolic_bp", "diastolic_bp", "heart_rate", "body_temp_f", "blood_glucose", "hemoglobin")
        }
        values["glucose_context"] = reading.glucose_context or None
        for field in ("hemoglobin", "blood_glucose"):
            carried = inputs.get(field)
            if values[field] is None and isinstance(carried, dict):
                values[field] = carried.get("value")
                if field == "blood_glucose":
                    values["glucose_context"] = carried.get("glucose_context")
        weeks = inputs.get("gestational_weeks")
        if weeks is None and values["hemoglobin"] is not None:
            age = calculate_gestational_age(self.pregnancy.edd, reading.recorded_at.date())
            weeks = age.weeks if age else None
        return clinical_categories.categorize(values, gestational_weeks=weeks)

    def __str__(self) -> str:
        return f"{self.pregnancy.patient.full_name} — {self.get_risk_level_display()}"

    @property
    def is_actionable(self) -> bool:
        return self.final_risk_level != self.LEVEL_LOW

    @property
    def needs_attention(self) -> bool:
        """Worth a clinician's attention regardless of review state -- either
        the risk itself is actionable (Medium/High), or the model's own
        confidence was below the hospital's threshold, whatever the level
        came out as (a flagged Low is still worth a second look). The two
        signals are independent: severity and model certainty don't move
        together. This is the single OR condition both the Risk Review
        Queue's query and ``resolve_risk_review()``'s guard key off of --
        keeping it here means neither can drift out of sync with the other.
        """
        return self.is_actionable or self.flagged_for_review

    @property
    def needs_review(self) -> bool:
        """Needs attention, nobody has resolved it yet, and the final level
        changed on this reading -- the same rule the Risk Review Queue lists
        against. A run of identical Medium rows is one change, not one review
        per reading (D17)."""
        return self.needs_attention and self.review_status == self.REVIEW_PENDING and self.level_changed


def _metric_choices():
    from momcare_model.safety_net import PLATFORM_RULES  # noqa: PLC0415

    return [(metric, rule.label) for metric, rule in PLATFORM_RULES.items()]


class DataBound(UUIDPrimaryKeyModel, TimeStampedModel):
    """A custom **normal** range for one metric, at one level (decision D6).

    Resolution is patient -> location -> organisation -> platform; the platform
    level is not a row at all but the guideline table in
    ``momcare_model.safety_net`` (proposal P5), so nothing here can move a
    severe line. A row holds only the normal min/max -- Medium and High are
    derived from it and from the platform's severe lines, and a range outside
    those lines is refused before it is saved.

    ``organization`` is always set, whatever the level: it is the RLS path and
    the scoping path, and it keeps a location- or patient-level row inside the
    hospital it was made in. ``location`` and ``patient`` say which narrower
    level the row is (at most one of them).
    """

    LEVEL_ORGANIZATION = "organization"
    LEVEL_LOCATION = "location"
    LEVEL_PATIENT = "patient"
    LEVEL_PLATFORM = "platform"
    LEVEL_CHOICES = [
        (LEVEL_ORGANIZATION, "Organization"),
        (LEVEL_LOCATION, "Location"),
        (LEVEL_PATIENT, "Patient"),
    ]

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        related_name="data_bounds",
    )
    location = models.ForeignKey(
        "locations.Location",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="data_bounds",
    )
    patient = models.ForeignKey(
        "patients.Patient",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="data_bounds",
    )
    metric = models.CharField(max_length=40, choices=_metric_choices)
    normal_min = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    normal_max = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["metric"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(location__isnull=True) | models.Q(patient__isnull=True),
                name="data_bound_one_level",
            ),
            models.UniqueConstraint(
                fields=["organization", "metric"],
                condition=models.Q(location__isnull=True, patient__isnull=True),
                name="one_org_bound_per_metric",
            ),
            models.UniqueConstraint(
                fields=["location", "metric"],
                condition=models.Q(location__isnull=False),
                name="one_location_bound_per_metric",
            ),
            models.UniqueConstraint(
                fields=["patient", "metric"],
                condition=models.Q(patient__isnull=False),
                name="one_patient_bound_per_metric",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.level} {self.metric}: {self.normal_min}-{self.normal_max}"

    @property
    def level(self) -> str:
        if self.patient_id:
            return self.LEVEL_PATIENT
        if self.location_id:
            return self.LEVEL_LOCATION
        return self.LEVEL_ORGANIZATION


class DataBoundChange(UUIDPrimaryKeyModel):
    """Append-only history of every data-bound change: who, when, old -> new, why.

    A bound decides whether a reading raises an alert, so "who widened her
    normal range, and when" must be answerable after the fact. Rows are only
    ever inserted (the service never updates or deletes them, and the admin is
    read-only). A reset back to the inherited value is a change too, with
    ``new_min``/``new_max`` null.
    """

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        related_name="data_bound_changes",
    )
    level = models.CharField(max_length=20, choices=DataBound.LEVEL_CHOICES)
    location = models.ForeignKey(
        "locations.Location",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="data_bound_changes",
    )
    patient = models.ForeignKey(
        "patients.Patient",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="data_bound_changes",
    )
    metric = models.CharField(max_length=40, choices=_metric_choices)
    old_min = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    old_max = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    new_min = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    new_max = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    reason = models.CharField(max_length=500)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    changed_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-changed_at"]
        indexes = [models.Index(fields=["organization", "-changed_at"])]

    def __str__(self) -> str:
        return f"{self.level} {self.metric} changed at {self.changed_at:%Y-%m-%d %H:%M}"


class DeviceCalibrationCheck(UUIDPrimaryKeyModel):
    """A cuff measurement taken beside the band, and how the band compared
    (Phase 15, "calibrate against a cuff").

    A clinician measures her blood pressure (and pulse) with a reference cuff
    during a visit while she wears the band. The server finds the band's
    5-minute window covering that moment and keeps both sides and their
    differences (band minus reference, the Bland-Altman convention). The
    per-model report (``vitals/calibration.py``) is plain statistics over
    these rows.

    Tenant data: ``organization`` is the hospital that took the measurement
    (RLS, ``monitoring/0027``). The band's values, the model and the firmware
    are *copied* onto the row, so the report never joins a reading -- after a
    transfer her readings move to the receiving hospital, while the check stays
    the measuring hospital's device-quality record (``KEPT_WITH_SENDER``).

    Never edited: a check taken wrongly (cuff on the wrong arm, she had just
    climbed stairs) is *voided* with a reason and drops out of every report.
    """

    MATCH_MATCHED = "matched"
    MATCH_NO_WINDOW = "no_window"
    MATCH_CHOICES = [
        (MATCH_MATCHED, "Matched to a band window"),
        (MATCH_NO_WINDOW, "No band window covers this time (yet)"),
    ]
    METHOD_AUTOMATED_CUFF = "automated_cuff"
    METHOD_AUSCULTATION = "auscultation"
    METHOD_CHOICES = [
        (METHOD_AUTOMATED_CUFF, "Automated upper-arm cuff"),
        (METHOD_AUSCULTATION, "Auscultation (manual cuff and stethoscope)"),
    ]

    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, related_name="device_calibration_checks"
    )
    device = models.ForeignKey(Device, on_delete=models.PROTECT, related_name="calibration_checks")
    # Whose wrist it was on. Kept as plain FKs and read by id: after a
    # transfer the measuring hospital can no longer see her rows.
    pregnancy = models.ForeignKey(
        "patients.Pregnancy", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    # Snapshots at match time: the report groups by these.
    device_model = models.ForeignKey(
        DeviceModel, on_delete=models.PROTECT, null=True, blank=True, related_name="calibration_checks"
    )
    firmware = models.CharField(max_length=64, blank=True)

    measured_at = models.DateTimeField()
    reference_method = models.CharField(max_length=20, choices=METHOD_CHOICES, default=METHOD_AUTOMATED_CUFF)
    # Make and model of the reference cuff (ideally one on a validated list).
    reference_device = models.CharField(max_length=120)
    reference_systolic = models.PositiveSmallIntegerField(null=True, blank=True)
    reference_diastolic = models.PositiveSmallIntegerField(null=True, blank=True)
    reference_heart_rate = models.PositiveSmallIntegerField(null=True, blank=True)
    notes = models.TextField(blank=True)

    match_status = models.CharField(max_length=20, choices=MATCH_CHOICES, default=MATCH_NO_WINDOW)
    # No database FK constraint on purpose: inbound FKs are what block
    # partitioning the readings table (Phase 13 ``partition_plan``); the band's
    # values are copied below, so this link is only for tracing.
    band_reading = models.ForeignKey(
        VitalReading, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", db_constraint=False
    )
    window_start = models.DateTimeField(null=True, blank=True)
    band_systolic = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    band_diastolic = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    band_heart_rate = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    # When the band's own BP pair was measured (a spot value inside the window)
    # and how far that is from the cuff, in seconds (band minus cuff).
    band_bp_measured_at = models.DateTimeField(null=True, blank=True)
    bp_gap_seconds = models.IntegerField(null=True, blank=True)
    diff_systolic = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    diff_diastolic = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    diff_heart_rate = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    matched_at = models.DateTimeField(null=True, blank=True)

    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    void_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-measured_at"]
        indexes = [
            models.Index(fields=["organization", "-measured_at"]),
            models.Index(fields=["device_model", "firmware"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(reference_systolic__isnull=False, reference_diastolic__isnull=False)
                    | models.Q(reference_heart_rate__isnull=False)
                ),
                name="calibration_check_has_reference",
            ),
        ]

    def __str__(self) -> str:
        return f"Calibration of {self.device_id} at {self.measured_at:%Y-%m-%d %H:%M}"
