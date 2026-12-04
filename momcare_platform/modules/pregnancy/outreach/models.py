"""Health camps, programmes and beneficiaries (Phase 10B).

Every table carries ``ngo`` and is under RLS on ``app.current_ngo_id``
(fail-closed). Her app reads camps through the bypass, filtered to verified NGOs
and upcoming, scheduled camps only.

A beneficiary is a mother enrolled through the NGO: her name, area, eligibility
and the band she holds -- no clinical data, and her name and area only while
she consents to the NGO band programme (``ngo_band_programme``, D22), read
live, as for band applications.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel


class HealthCamp(UUIDPrimaryKeyModel, TimeStampedModel):
    """A one-off outreach camp (MC-052): antenatal check-ups, supplements,
    counselling, band fitting... on a date, at a place."""

    STATUS_SCHEDULED = "scheduled"
    STATUS_COMPLETED = "completed"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_SCHEDULED, "Scheduled"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="health_camps")
    programme = models.ForeignKey(
        "outreach.Programme", null=True, blank=True, on_delete=models.PROTECT, related_name="camps"
    )
    title = models.CharField(max_length=150)
    description = models.TextField(max_length=2000, blank=True)
    # What mothers can get there, as short labels ("Antenatal check-up").
    services = models.JSONField(default=list, blank=True)
    starts_at = models.DateTimeField(db_index=True)
    ends_at = models.DateTimeField()
    country_code = models.CharField(max_length=2, default="PK")
    admin1 = models.ForeignKey("geo.AdminArea", on_delete=models.PROTECT, related_name="+")
    admin2 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    address = models.CharField(max_length=255)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    # What the team brings ([{"item": "BP cuffs", "quantity": 4}]).
    resources = models.JSONField(default=list, blank=True)
    expected_attendance = models.PositiveIntegerField(default=0)
    actual_attendance = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_SCHEDULED, db_index=True)
    status_note = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["starts_at"]
        indexes = [models.Index(fields=["ngo", "status", "starts_at"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")), name="camp_ends_after_start"
            ),
        ]

    def __str__(self) -> str:
        return self.title


class HealthCampCoordinator(UUIDPrimaryKeyModel):
    """A member of the NGO assigned to a camp. Its own table (not an implicit
    many-to-many) so it carries ``ngo`` and sits under the NGO policy."""

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="+")
    camp = models.ForeignKey(HealthCamp, on_delete=models.CASCADE, related_name="coordinators")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    assigned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["assigned_at"]
        constraints = [models.UniqueConstraint(fields=["camp", "user"], name="one_assignment_per_camp_member")]


class Programme(UUIDPrimaryKeyModel, TimeStampedModel):
    """A named, funded programme with targets (e.g. "Safe Motherhood Punjab
    2027", funded by a donor, 300 mothers and 150 bands)."""

    STATUS_ACTIVE = "active"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [(STATUS_ACTIVE, "Active"), (STATUS_CLOSED, "Closed")]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="programmes")
    name = models.CharField(max_length=150)
    description = models.TextField(max_length=2000, blank=True)
    funder = models.CharField(max_length=150, blank=True)
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)
    target_beneficiaries = models.PositiveIntegerField(null=True, blank=True)
    target_bands = models.PositiveIntegerField(null=True, blank=True)
    target_camps = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-starts_on", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["ngo", "name"], condition=models.Q(status="active"), name="programme_name_unique_while_active"
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Beneficiary(UUIDPrimaryKeyModel, TimeStampedModel):
    """A mother enrolled in a programme, from her approved band application
    (where her ``ngo_band_programme`` consent was recorded)."""

    ELIGIBLE = "eligible"
    UNDER_REVIEW = "under_review"
    NOT_ELIGIBLE = "not_eligible"
    ELIGIBILITY_CHOICES = [(ELIGIBLE, "Eligible"), (UNDER_REVIEW, "Under review"), (NOT_ELIGIBLE, "Not eligible")]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="beneficiaries")
    programme = models.ForeignKey(Programme, on_delete=models.PROTECT, related_name="beneficiaries")
    band_application = models.ForeignKey(
        "bands.BandApplication", on_delete=models.PROTECT, related_name="beneficiaries"
    )
    # Copied from the application; shown only while she consents.
    name = models.CharField(max_length=130)
    country_code = models.CharField(max_length=2)
    admin1 = models.ForeignKey("geo.AdminArea", on_delete=models.PROTECT, related_name="+")
    admin2 = models.ForeignKey("geo.AdminArea", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    eligibility = models.CharField(max_length=15, choices=ELIGIBILITY_CHOICES, default=ELIGIBLE)
    eligibility_notes = models.CharField(max_length=500, blank=True)
    enrolled_at = models.DateTimeField(default=timezone.now)
    enrolled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    exited_at = models.DateTimeField(null=True, blank=True)
    exit_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-enrolled_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["programme", "band_application"],
                condition=models.Q(exited_at__isnull=True),
                name="one_active_enrolment_per_programme",
            ),
        ]

    @property
    def is_active(self) -> bool:
        return self.exited_at is None


# ── Feedback surveys (Phase 21, design N8) ──────────────────────────────────


class Survey(UUIDPrimaryKeyModel, TimeStampedModel):
    """A short feedback survey the NGO admin builds for the women it serves.

    Questions are rating 1-5, yes/no, one choice, or short text (at most 500
    characters). They are editable while the survey is a draft and **frozen
    once it opens** (that is its version: every answer was given to exactly
    these questions). Audience: every member of the NGO's community register,
    or the beneficiaries of one programme."""

    STATUS_DRAFT = "draft"
    STATUS_OPEN = "open"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [(STATUS_DRAFT, "Draft"), (STATUS_OPEN, "Open"), (STATUS_CLOSED, "Closed")]

    AUDIENCE_ALL_MEMBERS = "all_members"
    AUDIENCE_PROGRAMME = "programme"
    AUDIENCE_CHOICES = [
        (AUDIENCE_ALL_MEMBERS, "Every woman in the NGO's community register"),
        (AUDIENCE_PROGRAMME, "The beneficiaries of one programme"),
    ]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="surveys")
    title = models.CharField(max_length=150)
    description = models.TextField(max_length=1000, blank=True)
    questions = models.JSONField(default=list)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    audience = models.CharField(max_length=15, choices=AUDIENCE_CHOICES, default=AUDIENCE_ALL_MEMBERS)
    programme = models.ForeignKey(Programme, null=True, blank=True, on_delete=models.PROTECT, related_name="surveys")
    opened_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(audience="programme", programme__isnull=False)
                | models.Q(audience="all_members", programme__isnull=True),
                name="survey_programme_matches_audience",
            ),
        ]

    def __str__(self) -> str:
        return self.title


class SurveyResponse(UUIDPrimaryKeyModel):
    """One woman's answers, **anonymous to the NGO**: who answered is never
    stored, only ``respondent_key`` -- an HMAC (the server's secret) of the
    survey and her community record, which stops a second answer from her
    without saying who she is, and differs per survey so her answers cannot be
    joined across surveys. Append-only (database trigger)."""

    CHANNEL_APP = "app"
    CHANNEL_FIELD_WORKER = "field_worker"
    CHANNEL_CHOICES = [(CHANNEL_APP, "Her app"), (CHANNEL_FIELD_WORKER, "With a field worker")]

    ngo = models.ForeignKey("ngo.Ngo", on_delete=models.PROTECT, related_name="+")
    survey = models.ForeignKey(Survey, on_delete=models.PROTECT, related_name="responses")
    client_id = models.UUIDField()
    respondent_key = models.CharField(max_length=64)
    channel = models.CharField(max_length=15, choices=CHANNEL_CHOICES)
    answers = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(fields=["survey", "respondent_key"], name="survey_one_response_per_respondent"),
            models.UniqueConstraint(fields=["survey", "client_id"], name="survey_response_client_id_unique"),
        ]
