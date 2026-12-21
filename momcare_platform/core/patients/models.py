from django.conf import settings
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.core.exceptions import ObjectDoesNotExist
from django.db import models
from django.db.models import Value
from django.db.models.functions import Concat, Lower, Upper
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from momcare_platform.core.common.models import AddressMixin, Deactivatable, TimeStampedModel, UUIDPrimaryKeyModel
from momcare_platform.core.common.obstetrics import (
    calculate_gestational_age,
    edd_from_lmp,
    episode_phase,
    gestational_age_long_display,
    postnatal_day,
)

DIETARY_PREFERENCE_CHOICES = [
    ("none", "No preference"),
    ("vegetarian", "Vegetarian"),
    ("vegan", "Vegan"),
    ("other", "Other"),
]

BLOOD_GROUP_CHOICES = [
    ("A+", "A+"),
    ("A-", "A−"),
    ("B+", "B+"),
    ("B-", "B−"),
    ("AB+", "AB+"),
    ("AB-", "AB−"),
    ("O+", "O+"),
    ("O-", "O−"),
]


# "First Last", as patient search matches it. One definition shared by the
# search view and the trigram index, because the index only helps a query whose
# expression is identical to the indexed one.
PATIENT_SEARCH_FULL_NAME = Concat("first_name", Value(" "), "last_name")


class Patient(UUIDPrimaryKeyModel, AddressMixin, Deactivatable, TimeStampedModel):
    """A person receiving care — the clinical identity.

    Deliberately separate from ``User``: a clinical identity is not an
    application identity. A woman enrolled at a rural clinic may never have an
    email address or a phone she controls, and she must still have a complete
    record. ``user`` is therefore optional and only appears once she is given
    access to the mobile app.

    Patient owns name, date of birth, phone, national ID and blood group.
    Where a ``user`` also exists, its own name fields are for authentication
    display only and are never read as clinical truth — one authoritative
    source, so the two can never disagree about who a patient is.

    Belongs to a Location, never directly to the Organization, preserving the
    Organization -> Location -> Patient hierarchy that tenant scoping relies on.
    """

    location = models.ForeignKey(
        "locations.Location",
        on_delete=models.PROTECT,
        related_name="patients",
    )
    # Denormalized from location.organization, the same way Device carries its
    # own direct organization FK — needed so national ID uniqueness (below) can be
    # scoped correctly. A hospital can have several locations; a
    # location-scoped constraint would miss a duplicate national ID at a different
    # branch of the same hospital.
    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        related_name="patients",
    )
    # Optional, and SET_NULL: losing an app account must never destroy a
    # clinical record. The previous CASCADE would have deleted the patient.
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="patient_profile",
        null=True,
        blank=True,
        help_text="Mobile app account, if she has one. A patient can exist without it.",
    )

    # ── Clinical identity ────────────────────────────────────────────────────
    # default="" satisfies the DB for a non-null column; the API requires a real
    # value, so an unnamed patient can never be created through it.
    first_name = models.CharField(_("first name"), max_length=60, default="")
    last_name = models.CharField(_("last name"), max_length=60, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    # Indexed but NOT unique, unlike User.phone: households share a phone, and a
    # husband's or neighbour's number is often the only contact available.
    phone = models.CharField(_("phone"), max_length=20, blank=True, db_index=True)
    # Not unique across the whole platform — the same woman may legitimately be
    # registered at two hospitals. It IS unique within one hospital (see the
    # constraint below): a national ID is a personal government ID, so two patients at
    # one hospital sharing one is far more likely a data-entry mistake than a
    # real case. null=True, never "", so two patients with no national ID at the same
    # hospital don't false-positive collide under that constraint.
    # noqa DJ001: null=True on a CharField is exactly what's wanted here. Ruff
    # exempts unique=True fields (see mrn below) because NULL is how you avoid
    # blank-value collisions; this field's uniqueness is a Meta constraint
    # instead, which the rule can't see, so the exemption is stated by hand.
    national_id = models.CharField(_("national ID"), max_length=20, blank=True, null=True, db_index=True)  # noqa: DJ001
    blood_group = models.CharField(max_length=3, choices=BLOOD_GROUP_CHOICES, blank=True)
    # Read by the monthly care plan so generated meals avoid what she cannot
    # eat. Lives on Patient, not Pregnancy: an allergy does not change between
    # pregnancies. An empty list means "none recorded", not "verified none".
    food_allergies = models.JSONField(default=list, blank=True)
    dietary_preference = models.CharField(max_length=20, choices=DIETARY_PREFERENCE_CHOICES, default="none")

    # ── Emergency contact ────────────────────────────────────────────────────
    emergency_contact_name = models.CharField(max_length=100, blank=True)
    emergency_contact_phone = models.CharField(max_length=20, blank=True)
    emergency_contact_relation = models.CharField(max_length=50, blank=True)
    # Captured now for a future notification feature — no send-logic exists
    # yet. Not a new kind of system user; just better-captured data on the
    # existing emergency contact.
    emergency_contact_email = models.EmailField(blank=True, default="")

    # Medical record number — an identifier, not clinical content. Supplied by
    # the hospital from its own numbering, never generated here. Unique within
    # one hospital (constraint below), not across the platform: two hospitals
    # each numbering from 0001 is normal, and a platform-wide check could only
    # be made by looking past RLS into other hospitals' records (it used to be
    # platform-wide, and a clash with another hospital surfaced as a 500).
    mrn = models.CharField(max_length=100, null=True, blank=True)  # noqa: DJ001 - NULL keeps MRN-less patients from colliding

    # When she agreed to be monitored. A single date, matching the reference
    # platform's own shape — deliberately not an event history: this records
    # that consent was given, not every time it changed.
    consent_date = models.DateField(null=True, blank=True)

    # The outside clinician involved in her care — the doctor who referred her
    # in, or a specialist she also sees. SET_NULL, not PROTECT: removing a
    # referral contact from the hospital's list must never be blocked by, or
    # cascade into, a patient's record.
    #
    # Distinct from emergency_contact_* above: that is her own family, stored
    # on her row; this is a shared record many patients can point at.
    secondary_provider = models.ForeignKey(
        "staff.SecondaryProvider",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="patients",
    )

    # ── Denormalized recency caches ─────────────────────────────────────────
    # Running "most recent" values, not calendar-month-scoped like
    # core.analytics.PatientAnalytics.monitoring_seconds -- there is no
    # meaning to "what was last_reading_at last March", so these live here
    # directly rather than on a per-period row. Kept correct by signals in
    # core.monitoring (sessions/notes) and modules.pregnancy.vitals
    # (readings) -- see each app's own signals.py. Feed the Monitoring
    # Follow-up / Unseen Readings / Reading Reminder care activities.
    last_monitoring_contact_at = models.DateTimeField(null=True, blank=True)
    last_reading_at = models.DateTimeField(null=True, blank=True)
    # Phase 3 (D17): ``recorded_at`` of the newest reading whose final risk
    # level differed from the one standing before it. "Unseen Readings" keys
    # off this rather than every reading, so a steady stream of band data at
    # an unchanged level does not keep her on the list. Written by
    # modules.pregnancy.vitals.services.reassess_risk().
    last_risk_change_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["mrn"]),
            models.Index(fields=["phone"]),
            models.Index(fields=["national_id"]),
            models.Index(fields=["last_name", "first_name"]),
            # Patient search (GET /api/patients/?search=) is a set of
            # icontains matches, which Postgres runs as
            # UPPER(col::text) LIKE UPPER('%term%'). A B-tree cannot serve a
            # leading wildcard; a trigram GIN index on exactly those UPPER(...)
            # expressions can. The full-name expression must match the
            # Concat() the view annotates, character for character, or the
            # planner will not use it (see PATIENT_SEARCH_FULL_NAME).
            GinIndex(
                OpClass(Upper("first_name"), name="gin_trgm_ops"),
                OpClass(Upper("last_name"), name="gin_trgm_ops"),
                OpClass(Upper(PATIENT_SEARCH_FULL_NAME), name="gin_trgm_ops"),
                OpClass(Upper("phone"), name="gin_trgm_ops"),
                OpClass(Upper("national_id"), name="gin_trgm_ops"),
                OpClass(Upper("mrn"), name="gin_trgm_ops"),
                name="patient_search_trgm",
            ),
        ]
        constraints = [
            # Scoped to the hospital, not the platform: the same woman may
            # legitimately hold a record at two hospitals. Conditional on
            # national_id IS NOT NULL so patients without one never collide.
            models.UniqueConstraint(
                fields=["organization", "national_id"],
                condition=models.Q(national_id__isnull=False),
                name="unique_national_id_per_organization",
            ),
            # Case-insensitive, matching the iexact check the onboarding
            # serializer runs first to turn a clash into a clean 400.
            models.UniqueConstraint(
                Lower("mrn"),
                "organization",
                condition=models.Q(mrn__isnull=False),
                name="unique_mrn_per_organization",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.full_name} ({self.mrn})" if self.mrn else self.full_name

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def has_app_account(self) -> bool:
        return self.user_id is not None

    @property
    def current_pregnancy(self):
        """The active pregnancy, if any. A patient has at most one at a time."""
        return self.pregnancies.filter(status=Pregnancy.STATUS_ACTIVE).first()

    @property
    def has_consent(self) -> bool:
        return self.consent_date is not None


class Pregnancy(UUIDPrimaryKeyModel, TimeStampedModel):
    """One pregnancy episode.

    Separate from Patient because a woman has several over her life, and each
    one's history is what makes the next one predictable — a previous
    complication is among the strongest risk signals there is. Holding these
    fields on Patient would mean each new pregnancy erased the last.

    Deliberately **not** Deactivatable and never deletable: a pregnancy is
    historical clinical fact. A mistake is corrected, not removed — including
    a loss, which must remain in the record precisely because it matters
    clinically.
    """

    STATUS_ACTIVE = "active"
    STATUS_DELIVERED = "delivered"
    STATUS_MISCARRIAGE = "miscarriage"
    STATUS_TERMINATION = "termination"
    STATUS_STILLBIRTH = "stillbirth"
    STATUS_ENDED_OTHER = "ended_other"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_DELIVERED, "Delivered"),
        (STATUS_MISCARRIAGE, "Miscarriage"),
        (STATUS_TERMINATION, "Termination"),
        (STATUS_STILLBIRTH, "Stillbirth"),
        (STATUS_ENDED_OTHER, "Ended — other"),
    ]

    # How the due date was arrived at. First-trimester ultrasound is more
    # accurate than LMP and supersedes it, so the model records which method is
    # authoritative rather than leaving a bare date of unknown provenance.
    EDD_FROM_LMP = "lmp"
    EDD_FROM_ULTRASOUND = "ultrasound"
    EDD_FROM_CLINICAL = "clinical"
    EDD_SOURCE_CHOICES = [
        (EDD_FROM_LMP, "Last menstrual period"),
        (EDD_FROM_ULTRASOUND, "Ultrasound dating"),
        (EDD_FROM_CLINICAL, "Clinical assessment"),
    ]

    patient = models.ForeignKey(
        "patients.Patient",
        on_delete=models.PROTECT,
        related_name="pregnancies",
    )

    lmp = models.DateField(
        _("last menstrual period"),
        null=True,
        blank=True,
        help_text="First day of the last period. May be unknown or unreliable.",
    )
    edd = models.DateField(
        _("estimated delivery date"),
        null=True,
        blank=True,
        help_text="Defaults to LMP + 280 days; override when ultrasound dating differs.",
    )
    edd_source = models.CharField(
        max_length=20,
        choices=EDD_SOURCE_CHOICES,
        default=EDD_FROM_LMP,
    )
    edd_confirmed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the dating was last confirmed or corrected.",
    )

    # Gravida = pregnancies including this one. Para = those reaching viable
    # gestation. Documented here because bare integers invite different
    # readings, and the difference between them is itself a risk signal.
    gravida = models.PositiveSmallIntegerField(null=True, blank=True)
    para = models.PositiveSmallIntegerField(null=True, blank=True)

    # The care team — one of each at a time. The lead clinician (provider) is
    # the accountable name alert escalation routes to; nurse and care_manager
    # are the supporting roles. Deliberately three plain columns rather than a
    # join table: no multi-nurse rotation, no handoff history, matching the
    # reference implementation's shape. See the patient-onboarding design doc.
    #
    # PROTECT preserves who was responsible. Staff is soft-deleted, so this
    # never blocks anything in practice — it guarantees history survives.
    provider = models.ForeignKey(
        "staff.Staff",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="assigned_pregnancies",
    )
    nurse = models.ForeignKey(
        "staff.Staff",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="nursed_pregnancies",
    )
    care_manager = models.ForeignKey(
        "staff.Staff",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="care_managed_pregnancies",
    )

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    outcome_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)

    # MC-013: set to 48 hours ahead when a clinician resolves one of her
    # alerts. Until then any safety-net breach raises a High alert at once,
    # to tiers 1 and 2 together. Never cleared: the watch ends when the
    # clock passes it (``on_watch``).
    watch_until = models.DateTimeField(null=True, blank=True)

    # ── Obstetric history ────────────────────────────────────────────────────
    # The standard antenatal booking-form questions, held here on the pregnancy
    # rather than in a table of their own: they are answered once per pregnancy
    # and never independently of it.
    #
    # Three-state rather than boolean, because "not asked" is clinically
    # different from "no" — a boolean silently turns an unknown into a
    # negative, which is exactly the direction that hides risk.
    #
    # Note the trained model does NOT currently read these (it takes 9 vitals;
    # see momcare_model/config.py::FEATURE_COLS). They are recorded because a
    # previous C-section or preeclampsia is textbook obstetric risk, and
    # whether they should feed scoring is one of the questions the outstanding
    # obstetrician review has to answer.
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"
    ANSWER_CHOICES = [(YES, "Yes"), (NO, "No"), (UNKNOWN, "Unknown")]

    FACTOR_FIELDS = [
        "previous_c_section",
        "previous_preeclampsia",
        "previous_gestational_diabetes",
        "previous_preterm_birth",
        "chronic_hypertension",
        "diabetes",
        "multiple_pregnancy",
        # Phase 16 (design C6): previous postpartum haemorrhage and stillbirth,
        # and the two conditions that complete the WHO/NICE aspirin high-risk
        # list (chronic kidney disease, autoimmune disease). Display, care
        # activities and reminders only -- the risk engine does not read them.
        "previous_pph",
        "previous_stillbirth",
        "chronic_kidney_disease",
        "autoimmune_disease",
    ]

    previous_c_section = models.CharField(max_length=10, choices=ANSWER_CHOICES, default=UNKNOWN)
    previous_preeclampsia = models.CharField(max_length=10, choices=ANSWER_CHOICES, default=UNKNOWN)
    previous_gestational_diabetes = models.CharField(max_length=10, choices=ANSWER_CHOICES, default=UNKNOWN)
    previous_preterm_birth = models.CharField(max_length=10, choices=ANSWER_CHOICES, default=UNKNOWN)
    chronic_hypertension = models.CharField(max_length=10, choices=ANSWER_CHOICES, default=UNKNOWN)
    diabetes = models.CharField(max_length=10, choices=ANSWER_CHOICES, default=UNKNOWN)
    multiple_pregnancy = models.CharField(max_length=10, choices=ANSWER_CHOICES, default=UNKNOWN)
    previous_pph = models.CharField(max_length=10, choices=ANSWER_CHOICES, default=UNKNOWN)
    previous_stillbirth = models.CharField(max_length=10, choices=ANSWER_CHOICES, default=UNKNOWN)
    chronic_kidney_disease = models.CharField(max_length=10, choices=ANSWER_CHOICES, default=UNKNOWN)
    autoimmune_disease = models.CharField(max_length=10, choices=ANSWER_CHOICES, default=UNKNOWN)
    # When her last pregnancy ended (birth or loss). The interpregnancy
    # interval is derived from it and this pregnancy's LMP (risk_factors.py),
    # never stored. Unknown stays unknown: no date, no interval.
    previous_birth_date = models.DateField(null=True, blank=True)

    # ── Weight gain (Phase 16, design C2, IOM 2009) ───────────────────────────
    # Height and the weight before this pregnancy; BMI is derived on read.
    # Where the pre-pregnancy weight came from matters to how far the chart can
    # be trusted, so it is recorded rather than assumed.
    WEIGHT_MEASURED = "measured"
    WEIGHT_SELF_REPORTED = "self_reported"
    WEIGHT_BOOKING_PROXY = "booking_proxy"
    WEIGHT_SOURCE_CHOICES = [
        (WEIGHT_MEASURED, "Measured before pregnancy"),
        (WEIGHT_SELF_REPORTED, "Her own report"),
        (WEIGHT_BOOKING_PROXY, "Weight at booking (first trimester)"),
    ]
    height_cm = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    pre_pregnancy_weight_kg = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    pre_pregnancy_weight_source = models.CharField(max_length=20, choices=WEIGHT_SOURCE_CHOICES, blank=True)

    # ── Discharge: the end of the episode (Phase 18, design X1 / C3) ──────────
    # The episode now runs to postnatal discharge, not to the birth: ``status``
    # stays ``active`` through the postnatal weeks and a ``BirthRecord``
    # (delivery app) marks the change of phase. Ending the episode -- by the
    # discharge endpoint or by the old status PATCH -- goes through one
    # service, ``delivery.services.end_episode``, which refuses while an alert
    # is live and returns a hospital band. These columns say when, why and by
    # whom it ended; ``discharge_note`` is the follow-up the clinician wrote for
    # the discharge summary.
    DISCHARGE_POSTNATAL_CARE_COMPLETED = "postnatal_care_completed"
    DISCHARGE_CARE_MOVED_ELSEWHERE = "care_moved_elsewhere"
    DISCHARGE_LOST_TO_FOLLOW_UP = "lost_to_follow_up"
    DISCHARGE_PREGNANCY_LOSS = "pregnancy_loss"
    DISCHARGE_MATERNAL_DEATH = "maternal_death"
    DISCHARGE_OUTCOME_RECORDED = "outcome_recorded"
    DISCHARGE_OTHER = "other"
    DISCHARGE_REASON_CHOICES = [
        (DISCHARGE_POSTNATAL_CARE_COMPLETED, "Postnatal care completed"),
        (DISCHARGE_CARE_MOVED_ELSEWHERE, "Care moved off the platform"),
        (DISCHARGE_LOST_TO_FOLLOW_UP, "Lost to follow-up"),
        (DISCHARGE_PREGNANCY_LOSS, "Pregnancy loss"),
        (DISCHARGE_MATERNAL_DEATH, "Maternal death"),
        # The old path: the status changed on the pregnancy form, no reason given.
        (DISCHARGE_OUTCOME_RECORDED, "Outcome recorded on the pregnancy form"),
        (DISCHARGE_OTHER, "Other"),
    ]
    discharged_at = models.DateTimeField(null=True, blank=True)
    discharge_reason = models.CharField(max_length=30, choices=DISCHARGE_REASON_CHOICES, blank=True)
    discharged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    discharge_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "pregnancies"
        indexes = [
            models.Index(fields=["patient", "status"]),
            models.Index(fields=["edd"]),
        ]
        constraints = [
            # At most one active pregnancy per patient — two would make
            # "which pregnancy is this reading for?" unanswerable.
            models.UniqueConstraint(
                fields=["patient"],
                condition=models.Q(status="active"),
                name="one_active_pregnancy_per_patient",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.patient.full_name} — {self.get_status_display()}"

    def save(self, *args, **kwargs):
        # Derive the EDD when it wasn't given but the LMP was; an explicit EDD
        # always wins, since it usually came from a scan.
        if self.edd is None and self.lmp is not None:
            self.edd = edd_from_lmp(self.lmp)
            self.edd_source = self.EDD_FROM_LMP
        super().save(*args, **kwargs)

    @property
    def region(self) -> str | None:
        """The model region for this pregnancy, via the hospital that enrolled her.

        Reached through the patient's location, the same path every other
        tenant-owned lookup takes. None means the population is outside what the
        model was trained on.
        """
        return self.patient.organization.region

    # ── The episode's phase (Phase 18, design X1) ────────────────────────────
    @property
    def birth(self):
        """Her birth record (delivery app), or None before the birth. A reverse
        one-to-one: lists ``select_related("birth_record")`` so this costs no
        query per row."""
        try:
            return self.birth_record
        except ObjectDoesNotExist:
            return None

    @property
    def delivered_at(self):
        birth = self.birth
        return birth.delivered_at if birth is not None else None

    @property
    def delivered_on(self):
        birth = self.birth
        return birth.delivered_on if birth is not None else None

    @property
    def phase(self) -> str:
        """``antenatal`` until a birth is recorded, ``postnatal`` after it --
        derived (core/common/obstetrics.py), never stored."""
        return episode_phase(self.delivered_at)

    @property
    def postnatal_day(self) -> int | None:
        from momcare_platform.core.common.timezones import resolve_location_tz  # noqa: PLC0415

        today = timezone.localtime(timezone.now(), resolve_location_tz(self.patient.location)).date()
        return postnatal_day(self.delivered_on, today)

    @property
    def gestational_age(self):
        """Live from the EDD — never stored, so it can never go stale. After a
        recorded birth it is frozen at the birth date (Phase 18, X1): a woman
        ten days after the birth is not "41 weeks pregnant"."""
        delivered_on = self.delivered_on
        if delivered_on is not None:
            return calculate_gestational_age(self.edd, delivered_on)
        return calculate_gestational_age(self.edd)

    @property
    def gestational_age_display(self) -> str:
        age = self.gestational_age
        return str(age) if age else "Unknown"

    @property
    def gestational_age_long_display(self) -> str | None:
        """Dashboard-friendly "7 months 2 weeks 4 days" form -- see
        ``gestational_age_long_display``'s own docstring. ``None``, not
        "Unknown", when there's no EDD yet -- callers already treat a
        missing pregnancy the same way they treat a missing value here."""
        return gestational_age_long_display(self.gestational_age)

    @property
    def is_active(self) -> bool:
        return self.status == self.STATUS_ACTIVE

    @property
    def on_watch(self) -> bool:
        return self.watch_until is not None and self.watch_until > timezone.now()

    @property
    def has_responsible_clinician(self) -> bool:
        """Whether someone is actually accountable for this pregnancy.

        A clinician who has left the hospital is soft-deleted, so the FK still
        resolves and the record still *looks* assigned. For a system that will
        route alerts to this person, an inactive assignment is the same silent
        failure as no assignment at all, and both must surface.
        """
        return self.provider is not None and self.provider.is_active

    @property
    def present_factors(self) -> list[str]:
        """Only those answered YES — never counts UNKNOWN as present."""
        return [f for f in self.FACTOR_FIELDS if getattr(self, f) == self.YES]

    @property
    def unanswered_factors(self) -> list[str]:
        """Surfaced so a clinician can see what was never asked."""
        return [f for f in self.FACTOR_FIELDS if getattr(self, f) == self.UNKNOWN]


class PatientProfile(UUIDPrimaryKeyModel, TimeStampedModel):
    """What a self-registered woman says about herself, once, before any hospital has her.

    One row per app account, kept on the account rather than on a hospital: she
    fills it in once and every join request she sends carries a copy. Only what
    ``User`` lacks lives here -- her name, phone, date of birth and address are
    already ``User`` columns, and a second copy would be a second place for
    the same fact to disagree with itself.

    Identity only. Nothing medical: history, allergies and pregnancy dating are
    a clinician's to record at the visit, on ``Patient`` and ``Pregnancy``.

    Not tenant data: there is no organization to scope on, and hospital staff
    never read this table -- they see the frozen snapshot on the (RLS
    protected) join request. Only the account owner reads or writes it, through
    an explicit ``user=request.user`` filter.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="account_profile",
    )
    # Optional: not every country issues a national ID. null=True, never "", so
    # the per-hospital uniqueness on Patient never trips over a blank.
    national_id = models.CharField(_("national ID"), max_length=20, blank=True, null=True)  # noqa: DJ001
    blood_group = models.CharField(max_length=3, choices=BLOOD_GROUP_CHOICES, blank=True)
    emergency_contact_name = models.CharField(max_length=100, blank=True)
    emergency_contact_phone = models.CharField(max_length=20, blank=True)
    emergency_contact_relation = models.CharField(max_length=50, blank=True)
    emergency_contact_email = models.EmailField(blank=True, default="")

    def __str__(self) -> str:
        return f"Profile of {self.user.email}"


class PatientJoinRequest(UUIDPrimaryKeyModel, TimeStampedModel):
    """A self-registered woman asking a hospital to take her on.

    She registers in the mobile app with no hospital attached, fills in what
    she knows about herself, and sends this to a hospital she picks. Until a
    hospital approves it there is no ``Patient`` row at all — only this
    request — because a Patient's whole invariant is "belongs to exactly one
    hospital", and a record belonging to nobody would break every query that
    relies on it.

    She may have one open request with each of several hospitals at once —
    the constraint below is per hospital, not overall. The first to approve
    gets her: ``Patient.user`` is a one-to-one, so one login belongs to one
    clinical record, and the remaining requests are marked WITHDRAWN rather
    than left pending against a woman who is already somebody's patient.

    ``draft`` is a snapshot of her profile at the moment she sent the request,
    in the same key names the hospital-side onboarding form uses. Deliberately
    JSON rather than a dozen mirrored columns: it is frozen, read-only
    context for the person filling in that form, and duplicating the patient
    schema here would mean changing two places every time a field moves.

    There is no approve action. The hospital opens the request in its normal
    onboarding form, completes the clinical fields, and saving that form
    (``POST /patients/`` with this request's id) is the approval: it calls the
    same ``onboard_patient()`` a walk-in uses. One creation path, so a woman
    who self-registered and one who walked in are the same kind of record.
    """

    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    # Closed because she joined somewhere else, not because this hospital
    # said no. Kept distinct from "rejected" so the record does not blame a
    # hospital for a decision it never made.
    STATUS_WITHDRAWN = "withdrawn"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_WITHDRAWN, "Withdrawn"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="join_requests",
        help_text="Her self-registered account, which has no organization yet.",
    )
    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.CASCADE,
        related_name="join_requests",
    )
    # The branch she asked for. Optional: she may name only the hospital, and a
    # branch closed or deleted since then must not strand the request -- both
    # fall back to the hospital's default location when she is onboarded.
    location = models.ForeignKey(
        "locations.Location",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="join_requests",
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    # A frozen copy of her profile, taken by the server when she sent the
    # request (see patients.profile.snapshot). Its keys are the ones the
    # hospital-side onboarding form uses, so it pre-fills that form as is.
    draft = models.JSONField(default=dict, blank=True)

    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    decision_note = models.TextField(blank=True)
    # The record approval created. PROTECT, like every other pointer at a
    # clinical record: the request is the audit trail of how that patient
    # came to exist.
    patient = models.ForeignKey(
        "patients.Patient",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="join_request",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "status"])]
        constraints = [
            # One live request per hospital at a time. Without this she could
            # spam one hospital, and a reviewer would not know which row is
            # the real one. A decided request never blocks a fresh attempt.
            models.UniqueConstraint(
                fields=["user", "organization"],
                condition=models.Q(status="pending"),
                name="one_pending_join_request_per_hospital",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user.email} → {self.organization.name} ({self.status})"

    @property
    def is_pending(self) -> bool:
        return self.status == self.STATUS_PENDING


# ── Per-purpose consent (Phase 4, decision D22) ──────────────────────────────

CONSENT_FAMILY_ALERTS = "family_alerts"
CONSENT_NGO_BAND_PROGRAMME = "ngo_band_programme"
CONSENT_EMERGENCY_LOCATION = "emergency_location"
CONSENT_DOCUMENT_STORAGE = "document_storage"
# Phase 14 (MC-020): her meal photo may be sent to an external AI model
# (OpenRouter) to name the foods. Without it the photo never leaves the platform.
CONSENT_AI_MEAL_RECOGNITION = "ai_meal_recognition"
# Phase 19 (design X5): the family members she invites may read five fixed,
# read-only views of her pregnancy. Withdrawing it revokes every grant.
CONSENT_FAMILY_ACCESS = "family_access"
# Her AI assistant (21 Dec 2026, docs/design/2026-12-21-patient-ai-assistant-design.md):
# her typed question (identifiers stripped) goes to an external AI model
# (OpenRouter). Without it no question leaves the platform.
CONSENT_AI_ASSISTANT = "ai_assistant"
CONSENT_PURPOSE_CHOICES = [
    (CONSENT_FAMILY_ALERTS, "Email alerts to her family members"),
    (CONSENT_NGO_BAND_PROGRAMME, "NGO health-band programme"),
    (CONSENT_EMERGENCY_LOCATION, "Share her location in an emergency"),
    (CONSENT_DOCUMENT_STORAGE, "Store her documents"),
    (CONSENT_AI_MEAL_RECOGNITION, "Send her meal photos to an AI model to recognise the food"),
    (CONSENT_FAMILY_ACCESS, "Let the family members she invites follow her pregnancy"),
    (CONSENT_AI_ASSISTANT, "Send her questions to an AI model to answer them"),
]

CONSENT_GRANTED = "granted"
CONSENT_WITHDRAWN = "withdrawn"
CONSENT_STATUS_CHOICES = [(CONSENT_GRANTED, "Granted"), (CONSENT_WITHDRAWN, "Withdrawn")]

CONSENT_VIA_PATIENT_APP = "patient_app"
CONSENT_VIA_STAFF = "staff"
CONSENT_VIA_CHOICES = [(CONSENT_VIA_PATIENT_APP, "Patient, in the app"), (CONSENT_VIA_STAFF, "Hospital staff")]


class PatientConsent(UUIDPrimaryKeyModel, TimeStampedModel):
    """Her current answer for one purpose (D22). The history is
    ``PatientConsentEvent``; this row is only the latest state, kept so
    ``has_consent()`` is one indexed read.

    Keyed on her *account* (``user``), her *clinical record* (``patient``), or
    both. A woman who has signed up in the app but is not yet any hospital's
    patient can already consent -- the NGO band programme is open to her before
    enrolment (D18) -- so a row may exist with ``user`` only and no hospital.
    When a hospital onboards her (``onboard_from_join_request``) those rows are
    linked to the new Patient and take its hospital, which is when the
    hospital starts to see them. A patient a hospital registered without an
    app account has ``patient`` only.

    Tenancy: ``organization`` is the patient's hospital (null before
    enrolment). RLS on ``organization_id`` like every tenant table, so a
    pre-enrolment row is visible to no hospital at all; only her own
    self-service views (which filter on ``user`` under ``bypass_rls``, like
    ``PatientSelfView``) and ``has_consent()`` read it.

    The general enrolment consent stays ``Patient.consent_date``.
    """

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="patient_consents",
    )
    patient = models.ForeignKey(
        Patient,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="consents",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="patient_consents",
    )
    purpose = models.CharField(max_length=30, choices=CONSENT_PURPOSE_CHOICES)
    status = models.CharField(max_length=10, choices=CONSENT_STATUS_CHOICES)
    # Which wording she was shown (settings.MOMCARE_CONSENT_TEXT_VERSIONS).
    text_version = models.CharField(max_length=32)
    changed_at = models.DateTimeField(default=timezone.now)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    recorded_via = models.CharField(max_length=15, choices=CONSENT_VIA_CHOICES)

    class Meta:
        ordering = ["purpose"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(patient__isnull=False) | models.Q(user__isnull=False),
                name="patient_consent_has_subject",
            ),
            # A row with a clinical record always carries that record's hospital.
            models.CheckConstraint(
                condition=models.Q(patient__isnull=True) | models.Q(organization__isnull=False),
                name="patient_consent_patient_has_organization",
            ),
            models.UniqueConstraint(
                fields=["patient", "purpose"],
                condition=models.Q(patient__isnull=False),
                name="unique_consent_per_patient_purpose",
            ),
            models.UniqueConstraint(
                fields=["user", "purpose"],
                condition=models.Q(user__isnull=False),
                name="unique_consent_per_user_purpose",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.purpose}: {self.status}"


class PatientConsentEvent(UUIDPrimaryKeyModel):
    """One change to one consent: append-only, never edited or deleted.

    Carries its own copy of what changed (purpose, status, text version, who,
    how) so the history reads correctly on its own, and its own
    ``organization`` for RLS (filled in when a pre-enrolment consent is linked
    to her hospital, like the consent row itself)."""

    consent = models.ForeignKey(PatientConsent, on_delete=models.PROTECT, related_name="events")
    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="patient_consent_events",
    )
    purpose = models.CharField(max_length=30, choices=CONSENT_PURPOSE_CHOICES)
    status = models.CharField(max_length=10, choices=CONSENT_STATUS_CHOICES)
    previous_status = models.CharField(max_length=10, choices=CONSENT_STATUS_CHOICES, blank=True)
    text_version = models.CharField(max_length=32)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    recorded_via = models.CharField(max_length=15, choices=CONSENT_VIA_CHOICES)
    # Optional free text from staff ("signed paper form at booking visit").
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["consent", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.purpose}: {self.previous_status or '-'} -> {self.status}"


# ── Emergency contacts (Phase 7, MC-003) ─────────────────────────────────────


class EmergencyContact(UUIDPrimaryKeyModel, Deactivatable, TimeStampedModel):
    """One of the people to reach when she needs help -- several per woman.

    Replaces the single ``emergency_contact_*`` columns on ``Patient`` and
    ``PatientProfile``. Those columns stay (the live portal still sends and
    reads them) but are now a **mirror of her primary contact**, written only
    by ``patients.emergency_contacts.sync_legacy_fields()``; a legacy write is
    turned into an edit of the primary row. They are deprecated and will be
    dropped once the portal reads ``emergency_contacts``.

    Keyed like ``PatientConsent``: on her clinical record (``patient``) once a
    hospital has her, or on her app account (``user``) before that -- she can
    keep her contacts in the app before any hospital has enrolled her. On
    enrolment her account's rows move onto the new record
    (``link_user_contacts_to_patient``). Exactly one of the two is set.

    Removing a contact deactivates it (records are never physically deleted;
    an alert email already sent to it still names it). The last active contact
    cannot be removed.

    Tenancy: ``organization`` is the patient's hospital, null before
    enrolment. RLS on ``organization_id`` like every tenant table, so a
    pre-enrolment row is visible to no hospital; her own views read it under
    ``bypass_rls()`` filtered on her identity.
    """

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="emergency_contacts",
    )
    patient = models.ForeignKey(
        Patient,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="emergency_contacts",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="emergency_contacts",
    )
    name = models.CharField(max_length=100)
    relation = models.CharField(max_length=50)
    phone = models.CharField(max_length=20)
    # Optional: not every relative has one. Needed for family alert emails.
    email = models.EmailField(blank=True, default="")
    is_primary = models.BooleanField(default=False)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["-is_primary", "order", "created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(patient__isnull=False) & models.Q(user__isnull=True))
                | (models.Q(patient__isnull=True) & models.Q(user__isnull=False)),
                name="emergency_contact_one_owner",
            ),
            models.CheckConstraint(
                condition=models.Q(patient__isnull=True) | models.Q(organization__isnull=False),
                name="emergency_contact_patient_has_organization",
            ),
            models.UniqueConstraint(
                fields=["patient"],
                condition=models.Q(is_primary=True, is_active=True, patient__isnull=False),
                name="one_primary_emergency_contact_per_patient",
            ),
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(is_primary=True, is_active=True, user__isnull=False),
                name="one_primary_emergency_contact_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.relation})"
