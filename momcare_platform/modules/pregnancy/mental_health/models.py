"""EPDS / PHQ-9 screenings and their follow-up (Phase 18, design C4).

``MentalHealthScreening`` is **append-only**: her answers are what she (or the
clinician interviewing her) gave at that moment, and a screening is never
edited -- a new one is a new row. ``total_score`` and ``self_harm_item_score``
are plain arithmetic on those immutable answers, stored with them; every
interpretation (threshold, severity band) is computed on read
(``instruments.interpretation``).

``ScreeningFollowUp`` (append-only too) is what a clinician did about a screen
that needs it (above the threshold, or any answer above zero on the self-harm
question). It is what takes her off the ``mental_health_follow_up`` care
activity -- a screen is never cleared by time or by a later screen.

Who sees what: clinicians only (provider, nurse, care manager); never the
hospital administrator beyond counts in reports, never an NGO, never family.
Her app shows her own answers and dates, never a score or a label.

Tenancy: ``organization`` copied from her patient (RLS, ``mental_health.0002``),
moved with her record on a transfer but never copied into the sender's
snapshot. The database refuses any UPDATE except of ``organization_id`` (the
transfer's move) and every DELETE.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import UUIDPrimaryKeyModel
from momcare_platform.core.common.obstetrics import PHASE_CHOICES
from momcare_platform.modules.pregnancy.mental_health import instruments


class MentalHealthScreening(UUIDPrimaryKeyModel):
    MODE_INTERVIEW = "interview"
    MODE_SELF = "self"
    MODE_CHOICES = [(MODE_INTERVIEW, "Asked by a clinician"), (MODE_SELF, "Completed in her app")]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="mental_health_screenings")
    pregnancy = models.ForeignKey(
        "patients.Pregnancy", on_delete=models.PROTECT, related_name="mental_health_screenings"
    )
    # The episode's phase when it was completed (a fact about that moment).
    phase = models.CharField(max_length=10, choices=PHASE_CHOICES)
    instrument = models.CharField(max_length=10, choices=instruments.CODE_CHOICES)
    mode = models.CharField(max_length=10, choices=MODE_CHOICES)
    language = models.CharField(max_length=5, default="en")
    # The chosen option index of each question, in order.
    answers = models.JSONField()
    total_score = models.PositiveSmallIntegerField()
    self_harm_item_score = models.PositiveSmallIntegerField()
    # The mental_health alert a self-harm answer raised (or sharpened).
    alert = models.ForeignKey("alerts.Alert", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    # Who sent it: her (self) or the clinician who asked her (interview).
    # NOT NULL author: prefetched, never joined (Phase 11 rule).
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    completed_at = models.DateTimeField(db_index=True)
    # Her app's own id for the submission: a replay returns the stored row.
    client_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-completed_at"]
        indexes = [
            models.Index(fields=["pregnancy", "-completed_at"]),
            models.Index(fields=["organization", "completed_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["pregnancy", "client_id"],
                condition=models.Q(client_id__isnull=False),
                name="one_screening_per_client_id",
            ),
            models.CheckConstraint(
                condition=models.Q(self_harm_item_score__lte=3) & models.Q(total_score__lte=30),
                name="screening_scores_in_range",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_instrument_display()} {self.completed_at:%Y-%m-%d} ({self.pregnancy_id})"

    @property
    def definition(self) -> instruments.Instrument:
        return instruments.INSTRUMENTS[self.instrument]

    @property
    def needs_follow_up(self) -> bool:
        return self.self_harm_item_score > 0 or self.total_score >= self.definition.threshold


def positive_screen_q(prefix: str = "") -> models.Q:
    """A screen that needs a clinician's follow-up, as a filter: above its
    instrument's threshold, or any self-harm answer above zero."""
    q = models.Q(**{f"{prefix}self_harm_item_score__gt": 0})
    for code, instrument in instruments.INSTRUMENTS.items():
        q |= models.Q(**{f"{prefix}instrument": code, f"{prefix}total_score__gte": instrument.threshold})
    return q


class ScreeningFollowUp(UUIDPrimaryKeyModel):
    OUTCOME_CONTACTED = "contacted"
    OUTCOME_REFERRED = "referred"
    OUTCOME_ALREADY_IN_CARE = "already_in_care"
    OUTCOME_DECLINED = "declined"
    OUTCOME_NO_FURTHER_ACTION = "no_further_action"
    OUTCOME_CHOICES = [
        (OUTCOME_CONTACTED, "Contacted and assessed"),
        (OUTCOME_REFERRED, "Referred to mental-health care"),
        (OUTCOME_ALREADY_IN_CARE, "Already under mental-health care"),
        (OUTCOME_DECLINED, "She declined further help"),
        (OUTCOME_NO_FURTHER_ACTION, "No further action needed (clinician's assessment)"),
    ]

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="+")
    screening = models.ForeignKey(MentalHealthScreening, on_delete=models.PROTECT, related_name="follow_ups")
    outcome = models.CharField(max_length=25, choices=OUTCOME_CHOICES)
    note = models.TextField(blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [models.Index(fields=["screening", "created_at"])]

    def __str__(self) -> str:
        return f"Follow-up {self.outcome} of {self.screening_id}"
