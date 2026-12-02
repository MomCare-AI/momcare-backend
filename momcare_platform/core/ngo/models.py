"""The NGO tenant (Phase 10A, decisions D1/D14/D22).

An NGO is **not** a hospital and is not an ``Organization`` with a flag: it is
its own tenant, with its own Postgres RLS variable (``app.current_ngo_id``).
Every hospital table compares against ``app.current_org_id`` only, so an NGO
session -- which never sets that variable -- reads zero hospital rows by
construction (the frontend contract's hard data rule: an NGO never sees vitals,
risk, obstetric history, notes or hospital patient lists).

``Ngo`` is both the application and the tenant, the way ``Organization`` is for
a hospital: it is created ``pending`` by the public application form, reviewed
in the platform console (pending -> under_review -> verified | rejected;
verified <-> suspended), and its members can sign in only while it is verified.
The rules live in ``review.py``; the frontend encodes the same table in
``platformAdminRepository.ts`` (NGO_TRANSITIONS).

A verified NGO's badge reads "Verified by MomCare" -- never "Government
verified": the platform team checks the documents against the issuing authority
by hand, but MomCare is not that authority (frontend design, 2 Oct 2026).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from momcare_platform.core.common.models import Deactivatable, TimeStampedModel, UUIDPrimaryKeyModel

BADGE_TEXT = "Verified by MomCare"

# The frontend's lists (momcare_web/src/features/ngo-onboarding/types.ts). The
# wizard is Pakistan-first today; "Other" keeps any other country possible.
REGISTRATION_AUTHORITIES = [
    "Securities and Exchange Commission of Pakistan (SECP)",
    "Social Welfare Department",
    "Registrar of Societies",
    "Charity Commission",
    "Other",
]
REGISTRATION_TYPES = [
    "Section 42 Company",
    "Voluntary Social Welfare Agency",
    "Registered Society",
    "Registered Charity",
    "Trust",
    "Other",
]
DESIGNATIONS = [
    "Director",
    "CEO",
    "Chairman",
    "Secretary",
    "President",
    "Founder",
    "Authorized Representative",
    "Other",
]


class Ngo(UUIDPrimaryKeyModel, TimeStampedModel):
    STATUS_PENDING = "pending"
    STATUS_UNDER_REVIEW = "under_review"
    STATUS_VERIFIED = "verified"
    STATUS_REJECTED = "rejected"
    STATUS_SUSPENDED = "suspended"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_UNDER_REVIEW, "Under review"),
        (STATUS_VERIFIED, BADGE_TEXT),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_SUSPENDED, "Suspended"),
    ]

    # Organisation details
    name = models.CharField(max_length=150)
    email = models.EmailField(max_length=254)
    phone = models.CharField(max_length=20)
    website = models.URLField(max_length=200, blank=True)
    country_code = models.CharField(max_length=2, default="PK", db_index=True)
    country = models.CharField(max_length=100, blank=True)
    admin1 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    admin2 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    address = models.CharField(max_length=255)

    # Registration and legal
    registration_authority = models.CharField(max_length=80)
    registration_type = models.CharField(max_length=60)
    registration_number = models.CharField(max_length=40, db_index=True)
    registration_date = models.DateField()
    registration_expiry_date = models.DateField(null=True, blank=True)
    ntn = models.CharField("tax number (NTN)", max_length=50, blank=True)

    # The person who applied for it, and who becomes its first admin.
    rep_name = models.CharField("representative name", max_length=120)
    rep_national_id = models.CharField("representative national ID (CNIC)", max_length=20)
    rep_designation = models.CharField("representative designation", max_length=40)
    rep_email = models.EmailField("representative email", max_length=254)
    rep_phone = models.CharField("representative phone", max_length=20)

    # The applicant ticked "the information is true and I am authorised to
    # apply" on the wizard's last step; the time is kept with the application.
    declaration_accepted_at = models.DateTimeField(null=True, blank=True)

    # Review
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    # The reason given on the latest reject / suspend (never a stale one).
    status_reason = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    # The NGO admin account made from the representative on approval.
    admin_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Short code in generated band serials (MCB-<code>-0001), unique per NGO.
    band_code = models.CharField(max_length=8, unique=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "-created_at"])]

    def __str__(self) -> str:
        return self.name

    @property
    def badge(self) -> str | None:
        return BADGE_TEXT if self.status == self.STATUS_VERIFIED else None

    @property
    def can_sign_in(self) -> bool:
        return self.status == self.STATUS_VERIFIED


class NgoDocument(UUIDPrimaryKeyModel, TimeStampedModel):
    """One uploaded document of an application. The file is a private
    ``MediaAsset`` (category ``ngo_document``, no hospital, no owner), so only
    the platform admin's bypass path reaches it; links are signed, 5 minutes.

    An uploaded certificate never verifies an NGO by itself: a platform admin
    checks it against the issuing authority and marks it verified or rejected
    (with a reason). Approval needs both required documents verified."""

    TYPE_REGISTRATION_CERTIFICATE = "registration_certificate"
    TYPE_INCORPORATION_CERTIFICATE = "incorporation_certificate"
    TYPE_RENEWAL_CERTIFICATE = "renewal_certificate"
    TYPE_AUTHORIZATION_LETTER = "authorization_letter"
    TYPE_NTN_DOCUMENT = "ntn_document"
    TYPE_OTHER = "other"
    TYPE_CHOICES = [
        (TYPE_REGISTRATION_CERTIFICATE, "Registration Certificate"),
        (TYPE_INCORPORATION_CERTIFICATE, "Registration / Incorporation Certificate"),
        (TYPE_RENEWAL_CERTIFICATE, "Renewal Certificate"),
        (TYPE_AUTHORIZATION_LETTER, "Authorization Letter"),
        (TYPE_NTN_DOCUMENT, "NTN / Tax Document"),
        (TYPE_OTHER, "Other Supporting Document"),
    ]
    REQUIRED_TYPES = (TYPE_REGISTRATION_CERTIFICATE, TYPE_AUTHORIZATION_LETTER)

    STATUS_PENDING = "pending"
    STATUS_VERIFIED = "verified"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [(STATUS_PENDING, "Pending"), (STATUS_VERIFIED, "Verified"), (STATUS_REJECTED, "Rejected")]

    ngo = models.ForeignKey(Ngo, on_delete=models.PROTECT, related_name="documents")
    doc_type = models.CharField(max_length=30, choices=TYPE_CHOICES)
    asset = models.ForeignKey("media.MediaAsset", on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    rejection_reason = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"{self.get_doc_type_display()} ({self.status})"


class NgoInfoRequest(UUIDPrimaryKeyModel):
    """ "Request more information": a message the platform team sent the
    applicant (by email), kept as part of the application."""

    ngo = models.ForeignKey(Ngo, on_delete=models.PROTECT, related_name="info_requests")
    message = models.TextField()
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    email_status = models.CharField(max_length=10, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at"]


class NgoServiceArea(UUIDPrimaryKeyModel, Deactivatable, TimeStampedModel):
    """Where an NGO works: a province (and optionally one district) from the
    Phase 1 geo tables. Used to route band applications (and, in Phase 10B,
    emergencies -- decision D15) and for the zone map. A province row with no
    district covers the whole province."""

    ngo = models.ForeignKey(Ngo, on_delete=models.PROTECT, related_name="service_areas")
    country_code = models.CharField(max_length=2)
    admin1 = models.ForeignKey("geo.AdminArea", on_delete=models.PROTECT, related_name="+")
    admin2 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["ngo", "admin1", "admin2"],
                condition=models.Q(is_active=True),
                name="ngo_service_area_unique_active",
                nulls_distinct=False,
            ),
        ]

    def __str__(self) -> str:
        return f"{self.ngo_id}: {self.admin2_id or self.admin1_id}"
