"""NGO field work (Phase 21, design N1 / N2 / X5 / X7).

**Whose data this is.** Every table here except the referral link belongs to the
NGO tenant (RLS on ``app.current_ngo_id``): it is what the NGO's own people
collected when they met a woman -- in her home, with her consent recorded by the
field worker. None of it is hospital data, none of it is copied into a hospital
record, and an NGO session still reads zero rows of every hospital table (the
hard data rule). A community member is **not** a patient: she may have no app
account and no hospital at all.

Two tables cross the boundary, each to exactly two tenants:

- ``CommunityReferral`` (and its events): the NGO that sent it and the hospital
  it was sent to (the ``CoordinationNote`` pattern). The hospital reads only the
  **frozen summary** sent with it -- never the NGO's register -- and the NGO
  reads back only the outcome category ("received / enrolled / declined").
- ``CommunityReferralLink``: hospital-only. Which patient a referral became;
  the NGO never reads it (its policy is on ``app.current_org_id`` alone).

**Offline sync** (X7): rows the field app creates carry its ``client_id``; a
replayed batch finds the stored row (unique per NGO, author and client id) and
answers ``duplicate``. Observations (visits, screenings, consent events) are
immutable once synced, in the database too; a correction is a new row naming the
one it corrects. Members are editable records: an edit names the
``updated_at`` it was made on (``base_updated_at``) and a stale one is a conflict.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel

# ── Consent (design X5): the NGO-side store ─────────────────────────────────

PURPOSE_COMMUNITY_OUTREACH = "community_outreach"
# Builder's call: her home's coordinates are more than "the NGO may keep my
# name and visit me" -- a separate purpose, so the field app never stores a
# location she was not asked about (never asked = no).
PURPOSE_HOME_LOCATION = "home_location"
PURPOSE_CHOICES = [
    (PURPOSE_COMMUNITY_OUTREACH, "The NGO may keep her details and record its home visits"),
    (PURPOSE_HOME_LOCATION, "The NGO may keep the location of her home"),
]
GRANTED = "granted"
WITHDRAWN = "withdrawn"
CONSENT_STATUS_CHOICES = [(GRANTED, "Granted"), (WITHDRAWN, "Withdrawn")]

METHOD_VERBAL = "verbal"
METHOD_SIGNED = "signed"
METHOD_THUMBPRINT = "thumbprint"
METHOD_APP = "app"
METHOD_CHOICES = [
    (METHOD_VERBAL, "Verbal, recorded by the field worker"),
    (METHOD_SIGNED, "Signed form"),
    (METHOD_THUMBPRINT, "Thumbprint"),
    (METHOD_APP, "In her own app"),
]
WORKER_METHODS = (METHOD_VERBAL, METHOD_SIGNED, METHOD_THUMBPRINT)

VIA_FIELD_APP = "field_app"
VIA_NGO_PORTAL = "ngo_portal"
VIA_HER_APP = "her_app"
VIA_CHOICES = [(VIA_FIELD_APP, "Field app"), (VIA_NGO_PORTAL, "NGO portal"), (VIA_HER_APP, "Her app")]


class CommunityMember(UUIDPrimaryKeyModel, TimeStampedModel):
    """A woman the NGO serves, in the NGO's own register.

    Kept only while she consents to ``community_outreach``: withdrawing it
    clears her name, phone, village, date of birth and home location
    (``deidentified_at``); her past visits stay, de-identified, so the
    programme's counts stay true. Her app account is linked only by **her**
    entering the six-digit code a worker shows her (``POST
    /api/my-community/link/``); the NGO sees that she is linked, never which
    account."""

    STATUS_ACTIVE = "active"
    STATUS_WITHDRAWN = "withdrawn"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_WITHDRAWN, "Consent withdrawn (de-identified)"),
        (STATUS_CLOSED, "Closed"),
    ]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="community_members")
    # The field app's id for the row it created (X7); NULL for none.
    client_id = models.UUIDField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    name = models.CharField(max_length=130, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    country_code = models.CharField(max_length=2, default="PK")
    admin1 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    admin2 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    village = models.CharField(max_length=120, blank=True)
    # What she says: an approximate age, or a date of birth when she knows it.
    age_years = models.PositiveSmallIntegerField(null=True, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    # Self-reported, the first day of the month she expects the birth. Never
    # pregnancy dating: no gestational age is derived from it.
    expected_delivery_month = models.DateField(null=True, blank=True)
    assigned_worker = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="community_members"
    )
    # Her app account, linked by her code (never shown to the NGO).
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="community_records"
    )
    linked_at = models.DateTimeField(null=True, blank=True)
    # Only with her ``home_location`` consent.
    home_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    home_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    # The six-digit link code: only its HMAC is stored, with an expiry.
    link_code_hash = models.CharField(max_length=64, blank=True, db_index=True)
    link_code_expires_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    deidentified_at = models.DateTimeField(null=True, blank=True)
    # The client id of the last edit applied (a replayed edit is a duplicate,
    # not a conflict with itself).
    last_edit_client_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["name", "created_at"]
        indexes = [models.Index(fields=["ngo", "assigned_worker", "status"])]
        constraints = [
            models.UniqueConstraint(
                fields=["ngo", "created_by", "client_id"],
                condition=Q(client_id__isnull=False),
                name="community_member_client_id_unique",
            ),
            models.UniqueConstraint(
                fields=["ngo", "user"], condition=Q(user__isnull=False), name="community_member_one_link_per_ngo"
            ),
            # Coordinates come as a pair, or not at all.
            models.CheckConstraint(
                condition=Q(home_latitude__isnull=True, home_longitude__isnull=True)
                | Q(home_latitude__isnull=False, home_longitude__isnull=False),
                name="community_member_home_pair",
            ),
        ]

    def __str__(self) -> str:
        return self.name or f"Member {str(self.pk)[:8]}"

    @property
    def is_deidentified(self) -> bool:
        return self.deidentified_at is not None


class CommunityConsent(UUIDPrimaryKeyModel, TimeStampedModel):
    """Her current answer for one purpose (the ``PatientConsent`` shape, in the
    NGO's tenant: hospital RLS must never hold NGO rows, and she may have no
    hospital at all). The history is ``CommunityConsentEvent``. No row = never
    asked = no."""

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="+")
    member = models.ForeignKey(CommunityMember, on_delete=models.PROTECT, related_name="consents")
    purpose = models.CharField(max_length=30, choices=PURPOSE_CHOICES)
    status = models.CharField(max_length=10, choices=CONSENT_STATUS_CHOICES)
    text_version = models.CharField(max_length=32)
    method = models.CharField(max_length=12, choices=METHOD_CHOICES)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_via = models.CharField(max_length=12, choices=VIA_CHOICES)
    changed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["purpose"]
        constraints = [
            models.UniqueConstraint(fields=["member", "purpose"], name="community_consent_one_per_purpose"),
        ]


class CommunityConsentEvent(UUIDPrimaryKeyModel):
    """Every change, append-only (a database trigger refuses UPDATE and
    DELETE). ``recorded_at`` is when it was given -- in the field, maybe days
    before the app synced it; ``created_at`` when the server stored it."""

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="+")
    member = models.ForeignKey(CommunityMember, on_delete=models.PROTECT, related_name="consent_events")
    purpose = models.CharField(max_length=30, choices=PURPOSE_CHOICES)
    status = models.CharField(max_length=10, choices=CONSENT_STATUS_CHOICES)
    previous_status = models.CharField(max_length=10, choices=CONSENT_STATUS_CHOICES, blank=True)
    text_version = models.CharField(max_length=32)
    method = models.CharField(max_length=12, choices=METHOD_CHOICES)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_via = models.CharField(max_length=12, choices=VIA_CHOICES)
    recorded_at = models.DateTimeField()
    client_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["recorded_at", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["ngo", "recorded_by", "client_id"],
                condition=Q(client_id__isnull=False),
                name="community_consent_event_client_id_unique",
            ),
        ]


# ── Visit checklists ────────────────────────────────────────────────────────

ITEM_YES_NO = "yes_no"
ITEM_CHOICE = "choice"
ITEM_NUMBER = "number"
ITEM_TEXT = "text"
ITEM_TYPES = (ITEM_YES_NO, ITEM_CHOICE, ITEM_NUMBER, ITEM_TEXT)

PHASE_ANTENATAL = "antenatal"
PHASE_POSTNATAL = "postnatal"
PHASE_ANY = "any"
VISIT_PHASE_CHOICES = [(PHASE_ANTENATAL, "Antenatal"), (PHASE_POSTNATAL, "Postnatal")]
CHECKLIST_PHASE_CHOICES = [*VISIT_PHASE_CHOICES, (PHASE_ANY, "Any visit")]


class VisitChecklist(UUIDPrimaryKeyModel, TimeStampedModel):
    """One version of a home-visit checklist the NGO admin writes. Items are
    yes/no, choice, number or short text, each with an optional source. A
    draft is edited in place; a published version is frozen (visits name the
    exact version they answered), and a change is a new version."""

    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_RETIRED = "retired"
    STATUS_CHOICES = [(STATUS_DRAFT, "Draft"), (STATUS_PUBLISHED, "Published"), (STATUS_RETIRED, "Retired")]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="visit_checklists")
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=500, blank=True)
    phase = models.CharField(max_length=10, choices=CHECKLIST_PHASE_CHOICES, default=PHASE_ANY)
    version = models.PositiveIntegerField(default=1)
    items = models.JSONField(default=list)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    published_at = models.DateTimeField(null=True, blank=True)
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["ngo", "name", "version"], name="visit_checklist_version_unique"),
            models.UniqueConstraint(
                fields=["ngo", "name"], condition=Q(status="published"), name="visit_checklist_one_published"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} v{self.version}"


# ── Home visits and screenings ──────────────────────────────────────────────


class HomeVisit(UUIDPrimaryKeyModel):
    """One visit a field worker made, as synced from the field app. Immutable
    once synced (database trigger), except that withdrawing her consent clears
    the visit's free text and check-in coordinates (``deidentified_at``)."""

    CHECKIN_GPS = "gps"
    CHECKIN_MANUAL = "manual"
    CHECKIN_NONE = "none"
    CHECKIN_CHOICES = [(CHECKIN_GPS, "GPS"), (CHECKIN_MANUAL, "Entered by hand"), (CHECKIN_NONE, "No check-in")]

    OUTCOME_NONE = "none"
    OUTCOME_ADVICE = "advice"
    OUTCOME_REFERRAL = "referral"
    OUTCOME_CHOICES = [
        (OUTCOME_NONE, "Nothing further"),
        (OUTCOME_ADVICE, "Advice given"),
        (OUTCOME_REFERRAL, "Referred"),
    ]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="home_visits")
    member = models.ForeignKey(CommunityMember, on_delete=models.PROTECT, related_name="visits")
    worker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="home_visits")
    client_id = models.UUIDField()
    visited_at = models.DateTimeField(db_index=True)
    checkin_method = models.CharField(max_length=6, choices=CHECKIN_CHOICES, default=CHECKIN_NONE)
    checkin_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    checkin_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    checkin_accuracy_m = models.PositiveIntegerField(null=True, blank=True)
    checkin_captured_at = models.DateTimeField(null=True, blank=True)
    # Straight-line metres from her registered home (only when both exist);
    # ``far_from_home`` flags > 500 m. A flag, never a refusal.
    distance_from_home_m = models.PositiveIntegerField(null=True, blank=True)
    far_from_home = models.BooleanField(null=True, blank=True)
    checklist = models.ForeignKey(
        VisitChecklist, null=True, blank=True, on_delete=models.PROTECT, related_name="visits"
    )
    answers = models.JSONField(default=dict, blank=True)
    phase = models.CharField(max_length=10, choices=VISIT_PHASE_CHOICES, default=PHASE_ANTENATAL)
    danger_signs = models.JSONField(default=list, blank=True)
    danger_severity = models.CharField(max_length=10, default="none")
    outcome = models.CharField(max_length=10, choices=OUTCOME_CHOICES, default=OUTCOME_NONE)
    notes = models.TextField(max_length=1000, blank=True)
    corrects = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="corrections")
    deidentified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-visited_at"]
        indexes = [models.Index(fields=["ngo", "member", "-visited_at"])]
        constraints = [
            models.UniqueConstraint(fields=["ngo", "worker", "client_id"], name="home_visit_client_id_unique"),
        ]


class ScreeningResult(UUIDPrimaryKeyModel):
    """Measurements the NGO took: at a home visit, in the community, or (Phase
    22, design N5) at one of its health camps.

    Levels come from ``momcare_model.safety_net.evaluate()`` with the
    **platform rules only** -- no hospital bounds, no risk model -- and are the
    NGO's own screening. A screening never becomes a ``VitalReading``: the
    hospital measures again (design §7). Immutable (database trigger).

    **A camp walk-in without consent** is stored without identity
    (``member`` NULL, ``context = camp``): her values count in the camp's
    figures and nothing else -- no name, no phone, no referral (a referral
    needs a woman in the register, with her consent). Only a camp screening may
    be anonymous (CHECK)."""

    CONTEXT_HOME_VISIT = "home_visit"
    CONTEXT_COMMUNITY = "community"
    CONTEXT_CAMP = "camp"
    CONTEXT_CHOICES = [
        (CONTEXT_HOME_VISIT, "At a home visit"),
        (CONTEXT_COMMUNITY, "In the community"),
        (CONTEXT_CAMP, "At a health camp"),
    ]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="screenings")
    # NULL only for a camp walk-in who did not consent to the NGO keeping her
    # details (counts only).
    member = models.ForeignKey(
        CommunityMember, null=True, blank=True, on_delete=models.PROTECT, related_name="screenings"
    )
    home_visit = models.ForeignKey(
        HomeVisit, null=True, blank=True, on_delete=models.PROTECT, related_name="screenings"
    )
    camp = models.ForeignKey(
        "outreach.HealthCamp", null=True, blank=True, on_delete=models.PROTECT, related_name="screenings"
    )
    context = models.CharField(max_length=12, choices=CONTEXT_CHOICES, default=CONTEXT_HOME_VISIT)
    worker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    client_id = models.UUIDField()
    measured_at = models.DateTimeField()
    systolic_bp = models.PositiveSmallIntegerField(null=True, blank=True)
    diastolic_bp = models.PositiveSmallIntegerField(null=True, blank=True)
    heart_rate = models.PositiveSmallIntegerField(null=True, blank=True)
    body_temp_f = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    hemoglobin = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    blood_glucose = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    glucose_context = models.CharField(max_length=15, blank=True)
    # The safety net's answer, frozen: overall level ('' = nothing checkable)
    # and the reasons (metric, value, rule, source) for each non-Low value.
    level = models.CharField(max_length=6, blank=True)
    reasons = models.JSONField(default=list, blank=True)
    corrects = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="corrections")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-measured_at"]
        indexes = [models.Index(fields=["camp", "measured_at"])]
        constraints = [
            models.UniqueConstraint(fields=["ngo", "worker", "client_id"], name="screening_client_id_unique"),
            # A camp screening names its camp, and only a camp screening does.
            models.CheckConstraint(
                condition=Q(context="camp", camp__isnull=False) | (~Q(context="camp") & Q(camp__isnull=True)),
                name="screening_camp_matches_context",
            ),
            # Only a camp walk-in may be anonymous.
            models.CheckConstraint(
                condition=Q(member__isnull=False) | Q(context="camp"),
                name="screening_identity_or_camp_walk_in",
            ),
        ]


# ── Community referral (N2) ─────────────────────────────────────────────────

URGENCY_EMERGENCY = "emergency"
URGENCY_URGENT = "urgent"
URGENCY_ROUTINE = "routine"
URGENCY_CHOICES = [(URGENCY_EMERGENCY, "Emergency"), (URGENCY_URGENT, "Urgent"), (URGENCY_ROUTINE, "Routine")]
URGENCY_RANK = {URGENCY_ROUTINE: 0, URGENCY_URGENT: 1, URGENCY_EMERGENCY: 2}


class CommunityReferral(UUIDPrimaryKeyModel, TimeStampedModel):
    """A woman the NGO sends to a hospital, with a closed loop.

    Visible to exactly two tenants: the NGO (``ngo``) and the receiving
    hospital (``to_organization``). The hospital reads the **frozen summary**
    sent with it (her name, phone, age, area, expected month, the NGO's own
    screening values labelled as the NGO's, the danger signs) and works the
    referral; the NGO reads back only the status and an outcome **category**
    (no free text travels back). Sent only with her acknowledgement, for this
    referral, that the summary goes to the named hospital."""

    STATUS_SENT = "sent"
    STATUS_RECEIVED = "received"
    STATUS_CONTACTED = "contacted"
    STATUS_ENROLLED = "enrolled"
    STATUS_NOT_ENROLLED = "not_enrolled"
    STATUS_DID_NOT_ATTEND = "did_not_attend"
    STATUS_CLOSED = "closed"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_SENT, "Sent"),
        (STATUS_RECEIVED, "Received by the hospital"),
        (STATUS_CONTACTED, "The hospital contacted her"),
        (STATUS_ENROLLED, "Enrolled"),
        (STATUS_NOT_ENROLLED, "Not enrolled"),
        (STATUS_DID_NOT_ATTEND, "Did not attend"),
        (STATUS_CLOSED, "Closed by the hospital"),
        (STATUS_CANCELLED, "Cancelled by the NGO"),
    ]
    OPEN_STATUSES = (STATUS_SENT, STATUS_RECEIVED, STATUS_CONTACTED)

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="community_referrals")
    member = models.ForeignKey(CommunityMember, on_delete=models.PROTECT, related_name="referrals")
    home_visit = models.ForeignKey(
        HomeVisit, null=True, blank=True, on_delete=models.PROTECT, related_name="referrals"
    )
    # Phase 22: the NGO's screening the referral was sent on (a camp's "refer
    # today"), so the camp's figures can say how many were referred and how
    # many ended enrolled. An id the hospital payload never shows.
    screening = models.ForeignKey(
        "community.ScreeningResult", null=True, blank=True, on_delete=models.PROTECT, related_name="referrals"
    )
    client_id = models.UUIDField(null=True, blank=True)
    to_organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, related_name="community_referrals"
    )
    to_location = models.ForeignKey(
        "locations.Location", null=True, blank=True, on_delete=models.PROTECT, related_name="community_referrals"
    )
    # Copied when sent: neither side joins the other's tenant tables.
    ngo_name = models.CharField(max_length=150)
    hospital_name = models.CharField(max_length=255)
    location_name = models.CharField(max_length=120, blank=True)
    urgency = models.CharField(max_length=10, choices=URGENCY_CHOICES, default=URGENCY_ROUTINE)
    reasons = models.JSONField(default=list)
    note = models.TextField(max_length=1000, blank=True)
    summary = models.JSONField(default=dict)
    # Her acknowledgement for this referral (design X5: per case).
    consent_acknowledged_at = models.DateTimeField()
    consent_text_version = models.CharField(max_length=32)
    consent_method = models.CharField(max_length=12, choices=METHOD_CHOICES)
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_SENT, db_index=True)
    outcome_reason = models.CharField(max_length=30, blank=True)
    sent_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    sent_by_name = models.CharField(max_length=130)
    sent_at = models.DateTimeField(default=timezone.now)
    received_at = models.DateTimeField(null=True, blank=True)
    contacted_at = models.DateTimeField(null=True, blank=True)
    outcome_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-sent_at"]
        indexes = [
            models.Index(fields=["to_organization", "status", "-sent_at"]),
            models.Index(fields=["ngo", "status", "-sent_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["ngo", "sent_by", "client_id"],
                condition=Q(client_id__isnull=False),
                name="community_referral_client_id_unique",
            ),
            # One open referral per woman per hospital: a second send from the
            # visit and from the portal must not reach the hospital twice.
            models.UniqueConstraint(
                fields=["member", "to_organization"],
                condition=Q(status__in=["sent", "received", "contacted"]),
                name="community_referral_one_open_per_hospital",
            ),
        ]

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN_STATUSES


class CommunityReferralEvent(UUIDPrimaryKeyModel):
    """Every step, append-only; both sides read them. ``actor_name`` is shown
    only to the actor's own side (names never cross the boundary)."""

    SIDE_NGO = "ngo"
    SIDE_HOSPITAL = "hospital"
    SIDE_CHOICES = [(SIDE_NGO, "NGO"), (SIDE_HOSPITAL, "Hospital")]

    referral = models.ForeignKey(CommunityReferral, on_delete=models.PROTECT, related_name="events")
    side = models.CharField(max_length=10, choices=SIDE_CHOICES)
    event_type = models.CharField(max_length=15, choices=CommunityReferral.STATUS_CHOICES)
    reason_category = models.CharField(max_length=30, blank=True)
    actor_name = models.CharField(max_length=130, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at"]


class CommunityReferralLink(UUIDPrimaryKeyModel):
    """Hospital-only: the patient a referral became. RLS on the hospital's own
    variable alone, so no NGO session can ever read it -- the NGO sees
    "enrolled at <hospital> on <date>" from the referral's own status."""

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    referral = models.OneToOneField(CommunityReferral, on_delete=models.PROTECT, related_name="link")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="community_referral_links")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
