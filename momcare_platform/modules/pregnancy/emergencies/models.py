"""Emergency transport (Phase 10B, decisions D15, D18, D19, D22).

**What an NGO may ever see of an emergency** (the frontend contract's hard data
rule): while the case is open and it owns it, *only* her location (lat/lng,
address, area), a callback number, a coarse severity (urgent / critical -- never
a vital sign) and the destination hospital. Never her name, a patient or
pregnancy id, a reading, a risk level, an alert or a note.

That rule is held by the shape of the tables, not by a serializer alone:

- ``EmergencyCase`` holds what may be shown to every NGO the request is routed
  to: the area, the coarse severity, the status and the timings. Its
  ``patient`` / ``alert`` links exist for the hospital; NGO payloads are built
  field by field and never read them.
- ``EmergencyContact`` holds the location and the callback number, in its own
  table, under an RLS policy that admits an NGO session **only through an
  active ``EmergencyAccessGrant``** (not revoked, not expired). The grant is
  created when the NGO accepts and revoked when the case closes or is
  cancelled, so access ends in the database, at the same moment.
- Routing (D15): one ``EmergencyOffer`` per verified NGO whose service area
  covers her district. The case's policy shows a *requested* case to an NGO
  holding an undeclined offer, and any case to the NGO that owns it. The first
  NGO to accept owns it (a conditional UPDATE, see ``services.accept``); the
  status leaves ``requested`` and every other NGO's view closes by the same
  policy, with nothing to clean up.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from momcare_platform.core.common.models import Deactivatable, TimeStampedModel, UUIDPrimaryKeyModel
from momcare_platform.core.organization.models import AppendOnlyModel

# ── Ambulances and crews ────────────────────────────────────────────────────


class Ambulance(UUIDPrimaryKeyModel, Deactivatable, TimeStampedModel):
    """One vehicle in an NGO's fleet.

    ``status`` stores only what a person sets -- available or off duty. "Busy"
    is never stored: it is read from the open case the vehicle is dispatched
    on, so a cancelled or closed case can never leave a vehicle stuck as busy
    (and a hospital cancelling a case never needs to write an NGO's row)."""

    TYPE_BLS = "bls"
    TYPE_ALS = "als"
    TYPE_PATIENT_TRANSPORT = "patient_transport"
    TYPE_OTHER = "other"
    TYPE_CHOICES = [
        (TYPE_BLS, "Basic life support"),
        (TYPE_ALS, "Advanced life support"),
        (TYPE_PATIENT_TRANSPORT, "Patient transport vehicle"),
        (TYPE_OTHER, "Other vehicle"),
    ]

    STATUS_AVAILABLE = "available"
    STATUS_BUSY = "busy"  # derived only (see above); never stored
    STATUS_OFF = "off"
    STORED_STATUS_CHOICES = [(STATUS_AVAILABLE, "Available"), (STATUS_OFF, "Off duty")]
    DISPLAY_STATUSES = (STATUS_AVAILABLE, STATUS_BUSY, STATUS_OFF)

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="ambulances")
    registration_number = models.CharField(max_length=40)
    vehicle_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default=TYPE_BLS)
    # Patients it can carry lying down / seated at once.
    capacity = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=10, choices=STORED_STATUS_CHOICES, default=STATUS_AVAILABLE)
    # Where it is stationed: an area from the geo tables, plus a free address.
    country_code = models.CharField(max_length=2, default="PK")
    base_admin1 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    base_admin2 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    base_address = models.CharField(max_length=255, blank=True)
    remarks = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["registration_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["ngo", "registration_number"],
                condition=models.Q(is_active=True),
                name="ambulance_registration_unique_per_ngo",
            ),
        ]

    def __str__(self) -> str:
        return self.registration_number


class CrewMember(UUIDPrimaryKeyModel, Deactivatable, TimeStampedModel):
    """A driver, paramedic or other crew member the NGO can call.

    Phase 22 (design N4): a crew member *may* be linked to an account of the
    same NGO (``user``, a field worker) -- the crew app then posts the
    ambulance's positions while it is on a case. Without one, the crew does not
    sign in and the coordinators run the portal, as before."""

    ROLE_DRIVER = "driver"
    ROLE_PARAMEDIC = "paramedic"
    ROLE_EMT = "emt"
    ROLE_NURSE = "nurse"
    ROLE_MIDWIFE = "midwife"
    ROLE_OTHER = "other"
    ROLE_CHOICES = [
        (ROLE_DRIVER, "Driver"),
        (ROLE_PARAMEDIC, "Paramedic"),
        (ROLE_EMT, "Emergency medical technician"),
        (ROLE_NURSE, "Nurse"),
        (ROLE_MIDWIFE, "Midwife"),
        (ROLE_OTHER, "Other"),
    ]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="crew_members")
    ambulance = models.ForeignKey(Ambulance, null=True, blank=True, on_delete=models.SET_NULL, related_name="crew")
    name = models.CharField(max_length=120)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=ROLE_DRIVER)
    phone = models.CharField(max_length=20)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="crew_records"
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            # One account is one active crew member (it posts one vehicle's fixes).
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(is_active=True, user__isnull=False),
                name="crew_member_one_active_per_account",
            ),
        ]


# ── Emergency cases ─────────────────────────────────────────────────────────

SEVERITY_URGENT = "urgent"
SEVERITY_CRITICAL = "critical"
# Coarse on purpose: the NGO learns how fast to move, never why.
SEVERITY_CHOICES = [(SEVERITY_URGENT, "Urgent"), (SEVERITY_CRITICAL, "Critical")]


class EmergencyCase(UUIDPrimaryKeyModel, TimeStampedModel):
    SOURCE_SOS = "sos"
    SOURCE_CLINICIAN = "clinician_request"
    # Phase 22 (design N4): an NGO coordinator opened it from an emergency
    # community referral; owned by that NGO at once, never routed to others.
    SOURCE_NGO_FIELD = "ngo_field"
    SOURCE_CHOICES = [
        (SOURCE_SOS, "SOS from her app"),
        (SOURCE_CLINICIAN, "Hospital request"),
        (SOURCE_NGO_FIELD, "Opened by the NGO from an emergency referral"),
    ]

    STATUS_REQUESTED = "requested"
    STATUS_ACCEPTED = "accepted"
    STATUS_DISPATCHED = "dispatched"
    STATUS_EN_ROUTE = "en_route"
    STATUS_ARRIVED = "arrived"
    STATUS_HANDED_TO_HOSPITAL = "handed_to_hospital"
    STATUS_CLOSED = "closed"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_REQUESTED, "Requested"),
        (STATUS_ACCEPTED, "Accepted"),
        (STATUS_DISPATCHED, "Ambulance dispatched"),
        (STATUS_EN_ROUTE, "En route"),
        (STATUS_ARRIVED, "Arrived"),
        (STATUS_HANDED_TO_HOSPITAL, "Handed to hospital"),
        (STATUS_CLOSED, "Closed"),
        (STATUS_CANCELLED, "Cancelled"),
    ]
    FINAL_STATUSES = (STATUS_CLOSED, STATUS_CANCELLED)
    OPEN_STATUSES = (
        STATUS_REQUESTED,
        STATUS_ACCEPTED,
        STATUS_DISPATCHED,
        STATUS_EN_ROUTE,
        STATUS_ARRIVED,
        STATUS_HANDED_TO_HOSPITAL,
    )
    # The vehicle is committed to the case in these.
    VEHICLE_STATUSES = (STATUS_DISPATCHED, STATUS_EN_ROUTE, STATUS_ARRIVED)

    SIDE_MOTHER = "mother"
    SIDE_HOSPITAL = "hospital"
    SIDE_NGO = "ngo"
    SIDE_SYSTEM = "system"
    SIDE_CHOICES = [
        (SIDE_MOTHER, "Her app"),
        (SIDE_HOSPITAL, "Hospital"),
        (SIDE_NGO, "NGO"),
        (SIDE_SYSTEM, "MomCare"),
    ]

    # How her location may be shared for this case (D22).
    CONSENT_SOS_PRESS = "sos_press"
    CONSENT_STANDING = "standing_consent"
    CONSENT_STAFF_CONFIRMED = "staff_confirmed"
    CONSENT_NGO_RECORDED = "ngo_recorded"
    CONSENT_BASIS_CHOICES = [
        (CONSENT_SOS_PRESS, "She pressed SOS after being told it shares her location (this case only)"),
        (CONSENT_STANDING, "Her emergency-location consent on record"),
        (CONSENT_STAFF_CONFIRMED, "Hospital staff confirmed she agreed"),
        (
            CONSENT_NGO_RECORDED,
            "Her acknowledgement recorded by the NGO with her emergency referral (this case only)",
        ),
    ]

    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_REQUESTED, db_index=True)
    severity = models.CharField(max_length=10, choices=SEVERITY_CHOICES)

    # Routing area (D15): what the NGOs see before they accept.
    country_code = models.CharField(max_length=2, blank=True)
    admin1 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    admin2 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    # Her account (SOS, or a patient with an app account) and her hospital
    # record. Hospital-side links: no NGO payload reads them.
    patient_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="emergency_cases"
    )
    patient = models.ForeignKey(
        "patients.Patient", null=True, blank=True, on_delete=models.PROTECT, related_name="emergency_cases"
    )
    alert = models.ForeignKey(
        "alerts.Alert", null=True, blank=True, on_delete=models.SET_NULL, related_name="emergency_cases"
    )
    # The responsible hospital: hers, the requesting one, or (for an SOS before
    # enrolment) the receiving hospital the NGO names. RLS admits it.
    organization = models.ForeignKey(
        "organization.Organization",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="emergency_cases",
    )
    # Where she is taken; defaults to ``organization``.
    destination_organization = models.ForeignKey(
        "organization.Organization", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    destination_name = models.CharField(max_length=255, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    # Location-sharing basis (D22; builder's call: pressing SOS counts as
    # consent for this one case and never turns her standing consent on).
    location_consent_basis = models.CharField(max_length=20, choices=CONSENT_BASIS_CHOICES)
    location_consent_at = models.DateTimeField(default=timezone.now)
    location_consent_text_version = models.CharField(max_length=20, blank=True)
    location_consent_record = models.ForeignKey(
        "patients.PatientConsent", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    owner_ngo = models.ForeignKey(
        "ngo.Ngo", null=True, blank=True, on_delete=models.PROTECT, related_name="emergency_cases"
    )
    ambulance = models.ForeignKey(
        Ambulance, null=True, blank=True, on_delete=models.PROTECT, related_name="emergency_cases"
    )
    eta_at = models.DateTimeField(null=True, blank=True)
    # Phase 22: how ``eta_at`` was last set -- "" by a person (the NGO's own
    # estimate), else the routing provider that computed it from the
    # ambulance's latest position (``straight_line`` is an estimate).
    eta_provider = models.CharField(max_length=20, blank=True)
    # Phase 22: the emergency community referral an NGO opened this case from.
    community_referral = models.ForeignKey(
        "community.CommunityReferral",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="emergency_cases",
    )

    requested_at = models.DateTimeField(default=timezone.now, db_index=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    en_route_at = models.DateTimeField(null=True, blank=True)
    arrived_at = models.DateTimeField(null=True, blank=True)
    handed_over_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by_side = models.CharField(max_length=10, choices=SIDE_CHOICES, blank=True)
    cancel_reason = models.CharField(max_length=500, blank=True)
    # The "nobody accepted in N minutes" hand-off to the hospital (D15).
    transport_escalated_at = models.DateTimeField(null=True, blank=True)
    outcome_note = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-requested_at"]
        indexes = [
            models.Index(fields=["status", "requested_at"]),
            models.Index(fields=["owner_ngo", "status"]),
            models.Index(fields=["organization", "status"]),
        ]
        constraints = [
            # One open case per woman: a second SOS press updates the first.
            models.UniqueConstraint(
                fields=["patient_user"],
                condition=models.Q(
                    status__in=["requested", "accepted", "dispatched", "en_route", "arrived", "handed_to_hospital"]
                ),
                name="one_open_emergency_per_account",
            ),
            models.UniqueConstraint(
                fields=["patient"],
                condition=models.Q(
                    status__in=["requested", "accepted", "dispatched", "en_route", "arrived", "handed_to_hospital"]
                ),
                name="one_open_emergency_per_patient",
            ),
            # Phase 22: one open case per emergency referral.
            models.UniqueConstraint(
                fields=["community_referral"],
                condition=models.Q(
                    status__in=["requested", "accepted", "dispatched", "en_route", "arrived", "handed_to_hospital"]
                ),
                name="one_open_emergency_per_referral",
            ),
            # Every status past "requested" (except a cancellation before
            # anyone accepted) has an owner.
            models.CheckConstraint(
                condition=models.Q(status__in=["requested", "cancelled"]) | models.Q(owner_ngo__isnull=False),
                name="accepted_emergency_has_owner",
            ),
        ]

    def __str__(self) -> str:
        return f"Emergency {self.pk} ({self.status})"

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN_STATUSES

    # Response-time metrics, in whole seconds (None until both ends exist).
    @staticmethod
    def _seconds(start, end) -> int | None:
        if start is None or end is None:
            return None
        return int((end - start).total_seconds())

    @property
    def seconds_to_accept(self) -> int | None:
        return self._seconds(self.requested_at, self.accepted_at)

    @property
    def seconds_to_dispatch(self) -> int | None:
        return self._seconds(self.requested_at, self.dispatched_at)

    @property
    def seconds_to_arrive(self) -> int | None:
        return self._seconds(self.requested_at, self.arrived_at)

    @property
    def seconds_to_handover(self) -> int | None:
        return self._seconds(self.requested_at, self.handed_over_at)


class EmergencyContact(UUIDPrimaryKeyModel, TimeStampedModel):
    """Her location and callback number for one case: the grant-gated part.

    RLS admits the case's hospital and, for an NGO session, only an NGO holding
    an active grant on this case (migration 0002). Her app reads her own under
    the bypass, filtered on her account."""

    case = models.OneToOneField(EmergencyCase, on_delete=models.PROTECT, related_name="contact")
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    accuracy_m = models.PositiveIntegerField(null=True, blank=True)
    location_updated_at = models.DateTimeField(null=True, blank=True)
    # Where to find her when there is no GPS fix (house, street, landmark).
    address = models.CharField(max_length=255, blank=True)
    callback_phone = models.CharField(max_length=20, blank=True)


class EmergencyOffer(UUIDPrimaryKeyModel):
    """The request routed to one NGO covering her district (D15)."""

    case = models.ForeignKey(EmergencyCase, on_delete=models.PROTECT, related_name="offers")
    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="emergency_offers")
    offered_at = models.DateTimeField(default=timezone.now)
    declined_at = models.DateTimeField(null=True, blank=True)
    declined_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    decline_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["offered_at"]
        constraints = [models.UniqueConstraint(fields=["case", "ngo"], name="one_offer_per_case_and_ngo")]


class EmergencyAccessGrant(UUIDPrimaryKeyModel):
    """The owning NGO's time-limited access to the case's contact row.

    Created on accept; revoked when the case closes or is cancelled. Also
    capped by ``expires_at`` (``MOMCARE_EMERGENCY_GRANT_MAX_HOURS``), so a case
    left open by mistake does not keep her location shared indefinitely. The
    contact table's RLS checks ``revoked_at IS NULL AND expires_at > now()``."""

    case = models.ForeignKey(EmergencyCase, on_delete=models.PROTECT, related_name="grants")
    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="emergency_grants")
    granted_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["-granted_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["case"], condition=models.Q(revoked_at__isnull=True), name="one_live_grant_per_case"
            ),
        ]

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None and self.expires_at > timezone.now()


class EmergencyEvent(UUIDPrimaryKeyModel, AppendOnlyModel):
    """The case's log, oldest first. Append-only (model guard + trigger).
    Readable by whoever can read the case (the policy joins through it)."""

    TYPE_REQUESTED = "requested"
    TYPE_ROUTED = "routed"
    TYPE_DECLINED = "declined"
    TYPE_ACCEPTED = "accepted"
    TYPE_DISPATCHED = "dispatched"
    TYPE_EN_ROUTE = "en_route"
    TYPE_ARRIVED = "arrived"
    TYPE_HANDED_TO_HOSPITAL = "handed_to_hospital"
    TYPE_CLOSED = "closed"
    TYPE_CANCELLED = "cancelled"
    TYPE_ESCALATED = "escalated_to_hospital"
    TYPE_LOCATION_UPDATED = "location_updated"
    TYPE_ETA_UPDATED = "eta_updated"
    TYPE_DESTINATION_SET = "destination_set"
    TYPE_ACCESS_REVOKED = "access_revoked"
    TYPE_CHOICES = [
        (TYPE_REQUESTED, "Requested"),
        (TYPE_ROUTED, "Sent to NGOs covering the area"),
        (TYPE_DECLINED, "Declined by an NGO"),
        (TYPE_ACCEPTED, "Accepted"),
        (TYPE_DISPATCHED, "Ambulance dispatched"),
        (TYPE_EN_ROUTE, "En route"),
        (TYPE_ARRIVED, "Arrived"),
        (TYPE_HANDED_TO_HOSPITAL, "Handed to hospital"),
        (TYPE_CLOSED, "Closed"),
        (TYPE_CANCELLED, "Cancelled"),
        (TYPE_ESCALATED, "Hospital asked to arrange transport"),
        (TYPE_LOCATION_UPDATED, "Location updated"),
        (TYPE_ETA_UPDATED, "Arrival time updated"),
        (TYPE_DESTINATION_SET, "Destination hospital set"),
        (TYPE_ACCESS_REVOKED, "Location access ended"),
    ]

    case = models.ForeignKey(EmergencyCase, on_delete=models.PROTECT, related_name="events")
    event_type = models.CharField(max_length=30, choices=TYPE_CHOICES)
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20, blank=True)
    side = models.CharField(max_length=10, choices=EmergencyCase.SIDE_CHOICES)
    # The NGO that acted (declines are shown only to that NGO).
    ngo = models.ForeignKey("ngo.Ngo", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]


# ── Coordination notes ──────────────────────────────────────────────────────


class CoordinationNote(UUIDPrimaryKeyModel, AppendOnlyModel):
    """A note between one NGO and one hospital about one emergency case or one
    band loan to that hospital. Not a chat: no threads, no other parties, and
    both sides read the same list. RLS admits exactly those two tenants
    (``ngo_id`` or ``organization_id``). Append-only: a correction is a new
    note."""

    SIDE_NGO = "ngo"
    SIDE_HOSPITAL = "hospital"
    SIDE_CHOICES = [(SIDE_NGO, "NGO"), (SIDE_HOSPITAL, "Hospital")]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="coordination_notes")
    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, related_name="coordination_notes"
    )
    case = models.ForeignKey(
        EmergencyCase, null=True, blank=True, on_delete=models.PROTECT, related_name="coordination_notes"
    )
    band_loan = models.ForeignKey(
        "bands.BandLoan", null=True, blank=True, on_delete=models.PROTECT, related_name="coordination_notes"
    )
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    author_name = models.CharField(max_length=130)
    side = models.CharField(max_length=10, choices=SIDE_CHOICES)
    body = models.TextField(max_length=2000)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(case__isnull=False, band_loan__isnull=True)
                    | models.Q(case__isnull=True, band_loan__isnull=False)
                ),
                name="coordination_note_one_subject",
            ),
        ]


# ── Live ambulance positions (Phase 22, design N4) ──────────────────────────


class AmbulancePosition(UUIDPrimaryKeyModel):
    """One GPS fix of an ambulance **while it is committed to a case**
    (dispatched, en route, arrived): accepted only then, from the crew's app or
    a coordinator relaying it. Idempotent on (ambulance, ``recorded_at``): a
    replayed batch stores nothing twice.

    **Who reads it.** The owning NGO while its access grant on the case is
    active, and the case's hospital while the vehicle is committed -- the same
    moments her own location is shared, so the last fixes near her home are
    never a back door to her location after the case ends. RLS holds this in
    the database (migration 0004); her app reads only the ETA derived from it.

    **Retention.** Append-only (UPDATE refused by trigger); ``manage.py
    prune_ambulance_positions`` deletes a finished case's fixes after
    ``MOMCARE_AMBULANCE_POSITION_RETENTION_DAYS`` (30), keeping its first and
    last point (crew privacy)."""

    SOURCE_CREW_APP = "crew_app"
    SOURCE_PORTAL = "ngo_portal"
    SOURCE_CHOICES = [(SOURCE_CREW_APP, "The crew's app"), (SOURCE_PORTAL, "Relayed by a coordinator")]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="+")
    ambulance = models.ForeignKey(Ambulance, on_delete=models.PROTECT, related_name="positions")
    case = models.ForeignKey(EmergencyCase, on_delete=models.PROTECT, related_name="ambulance_positions")
    latitude = models.DecimalField(max_digits=9, decimal_places=6)
    longitude = models.DecimalField(max_digits=9, decimal_places=6)
    accuracy_m = models.PositiveIntegerField(null=True, blank=True)
    speed_kmh = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    heading_deg = models.PositiveSmallIntegerField(null=True, blank=True)
    recorded_at = models.DateTimeField()
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    source = models.CharField(max_length=12, choices=SOURCE_CHOICES)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["recorded_at"]
        indexes = [models.Index(fields=["case", "recorded_at"])]
        constraints = [
            models.UniqueConstraint(fields=["ambulance", "recorded_at"], name="ambulance_position_once_per_instant"),
            models.CheckConstraint(
                condition=models.Q(heading_deg__isnull=True) | models.Q(heading_deg__lte=359),
                name="ambulance_position_heading_range",
            ),
        ]


# ── Crew rota and training records (Phase 22, design N7) ────────────────────


class CrewShift(UUIDPrimaryKeyModel, TimeStampedModel):
    """A crew member on duty, on one ambulance (or on call without one), from
    ``starts_at`` to ``ends_at``. Two live shifts of one person never overlap
    (refused in the service under a row lock on the crew member -- no
    ``btree_gist`` extension needed). "On duty now" is derived from the rota;
    the ambulance's own status (available / off) is never changed by it."""

    STATUS_SCHEDULED = "scheduled"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [(STATUS_SCHEDULED, "Scheduled"), (STATUS_CANCELLED, "Cancelled")]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="+")
    crew_member = models.ForeignKey(CrewMember, on_delete=models.PROTECT, related_name="shifts")
    ambulance = models.ForeignKey(Ambulance, null=True, blank=True, on_delete=models.PROTECT, related_name="shifts")
    role = models.CharField(max_length=20, choices=CrewMember.ROLE_CHOICES)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    note = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_SCHEDULED, db_index=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["starts_at"]
        indexes = [
            models.Index(fields=["ngo", "starts_at"]),
            models.Index(fields=["crew_member", "starts_at"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")), name="crew_shift_ends_after"
            ),
        ]


class TrainingRecord(UUIDPrimaryKeyModel, Deactivatable, TimeStampedModel):
    """A course someone of the NGO completed: a crew member **or** one of the
    NGO's own accounts (a field worker, a coordinator), never both (CHECK).
    ``expires_on`` empty = no expiry. Expiring within 30 days is derived on
    read (``/training-records/expiring/``) and opens a
    ``certification_expiring`` NGO task (the sweep). No certificate file in v1:
    the NGO has no file store of its own yet (design N7)."""

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="+")
    crew_member = models.ForeignKey(
        CrewMember, null=True, blank=True, on_delete=models.PROTECT, related_name="training_records"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="training_records"
    )
    course = models.CharField(max_length=150)
    provider = models.CharField(max_length=150, blank=True)
    certificate_number = models.CharField(max_length=60, blank=True)
    completed_on = models.DateField()
    expires_on = models.DateField(null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["expires_on", "course"]
        indexes = [models.Index(fields=["ngo", "is_active", "expires_on"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(crew_member__isnull=False, user__isnull=True)
                | models.Q(crew_member__isnull=True, user__isnull=False),
                name="training_record_one_holder",
            ),
            models.CheckConstraint(
                condition=models.Q(expires_on__isnull=True) | models.Q(expires_on__gte=models.F("completed_on")),
                name="training_record_expires_after_completion",
            ),
        ]
