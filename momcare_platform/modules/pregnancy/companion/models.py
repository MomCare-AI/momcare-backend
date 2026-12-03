"""Her app's companions (Phase 19, design P1-P3).

``FetalMovementLog`` -- a baby-movement session: when, for how long, an
optional count she keeps for herself (never judged), and how the movements
compared with her baby's usual pattern. **Not a kick counter with a limit**:
WHO ANC 2016 rec. B.2.1 recommends count-to-ten charts only in research, and
RCOG GTG 57 / NHS advise knowing her baby's own pattern and acting at once on
a change. "Less than usual" or "none" always files the existing
``reduced_fetal_movement`` danger sign (``symptom_report``), which raises the
High symptom alert through the one path (D19: never a risk change). Never a
``VitalReading``.

``ContractionSession`` -- a contraction-timer session she chose to save: the
list of contractions (start, end). Arithmetic only on read (durations,
intervals); no alert and no verdict computed from a number.

``BirthPlan`` -- her birth preparedness and complication readiness plan
(JHPIEGO/MNH BP/CR matrix; WHO PCPNC C14). Keyed like ``EmergencyContact``: on
her account before enrolment (``organization``/``patient``/``pregnancy`` NULL),
attached to her pregnancy (and its hospital) at enrolment or once a pregnancy
is open; one plan per pregnancy. Her care team reads it and marks it reviewed.

Tenancy: ``organization`` copied from her patient when written (Phase 8
style), RLS on it (``companion.0002``); a pre-enrolment plan has none and is
read only by her own views under the bypass, filtered on her account. The
three tables move with her record on a transfer (``_DENORMALISED``).
Observations (movement logs, contraction sessions) are immutable once saved
(design X7); nothing here is ever deleted.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel
from momcare_platform.modules.pregnancy.companion import guidance


class FetalMovementLog(UUIDPrimaryKeyModel, TimeStampedModel):
    PATTERN_AS_USUAL = "as_usual"
    PATTERN_LESS = "less_than_usual"
    PATTERN_NONE = "none"
    PATTERN_CHOICES = [
        (PATTERN_AS_USUAL, "As usual"),
        (PATTERN_LESS, "Less than usual"),
        (PATTERN_NONE, "No movements"),
    ]
    # Either one files the reduced-movement danger sign (always; no opt-out).
    REDUCED_PATTERNS = (PATTERN_LESS, PATTERN_NONE)

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="fetal_movement_logs")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="fetal_movement_logs")
    # Offline replay key (design X7): a second upload of the same log returns it.
    client_id = models.UUIDField(null=True, blank=True)
    started_at = models.DateTimeField(db_index=True)
    duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    # Her own count, if she kept one. Stored and shown back to her; never
    # compared with anything (there is no sourced number to compare it with).
    movements_counted = models.PositiveSmallIntegerField(null=True, blank=True)
    pattern = models.CharField(max_length=20, choices=PATTERN_CHOICES)
    note = models.CharField(max_length=500, blank=True)
    # The danger-sign report a reduced pattern filed (and through it the alert).
    symptom_report = models.ForeignKey(
        "symptoms.SymptomReport", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    logged_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-started_at"]
        indexes = [models.Index(fields=["organization", "pregnancy", "-started_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["pregnancy", "client_id"],
                condition=models.Q(client_id__isnull=False),
                name="one_fetal_movement_log_per_client_id",
            ),
        ]

    def __str__(self) -> str:
        return f"Movements {self.started_at:%Y-%m-%d %H:%M}: {self.pattern}"

    @property
    def is_reduced(self) -> bool:
        return self.pattern in self.REDUCED_PATTERNS


class ContractionSession(UUIDPrimaryKeyModel, TimeStampedModel):
    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="contraction_sessions")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="contraction_sessions")
    client_id = models.UUIDField(null=True, blank=True)
    # The first contraction's start and the last one's end (from the list).
    started_at = models.DateTimeField(db_index=True)
    ended_at = models.DateTimeField()
    # [{"start": ISO 8601, "end": ISO 8601}, ...] in time order, validated by
    # the service (ordered, not overlapping, each within the plausibility line).
    contractions = models.JSONField(default=list)
    note = models.CharField(max_length=500, blank=True)
    logged_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-started_at"]
        indexes = [models.Index(fields=["organization", "pregnancy", "-started_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["pregnancy", "client_id"],
                condition=models.Q(client_id__isnull=False),
                name="one_contraction_session_per_client_id",
            ),
            models.CheckConstraint(
                condition=models.Q(ended_at__gte=models.F("started_at")), name="contraction_session_ends_after_start"
            ),
        ]

    def __str__(self) -> str:
        return f"Contractions {self.started_at:%Y-%m-%d %H:%M} ({len(self.contractions or [])})"


class BirthPlan(UUIDPrimaryKeyModel, TimeStampedModel):
    # Her account: she writes the plan (before enrolment too).
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="birth_plans")
    organization = models.ForeignKey(
        "organization.Organization", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    patient = models.ForeignKey(
        "patients.Patient", on_delete=models.PROTECT, null=True, blank=True, related_name="birth_plans"
    )
    pregnancy = models.OneToOneField(
        "patients.Pregnancy", on_delete=models.PROTECT, null=True, blank=True, related_name="birth_plan"
    )

    # Where (a hospital on MomCare, or a named facility, home, or not decided).
    planned_place = models.CharField(max_length=20, choices=guidance.PLACE_CHOICES, default=guidance.PLACE_NOT_DECIDED)
    # A hospital from /api/hospitals/; its name is COPIED (never joined: she may
    # be planning to give birth at a hospital her session cannot read).
    planned_organization = models.ForeignKey(
        "organization.Organization", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    planned_facility_name = models.CharField(max_length=200, blank=True)
    attendant = models.CharField(
        max_length=25, choices=guidance.ATTENDANT_CHOICES, default=guidance.ATTENDANT_NOT_DECIDED
    )
    attendant_name = models.CharField(max_length=100, blank=True)
    transport = models.CharField(
        max_length=20, choices=guidance.TRANSPORT_CHOICES, default=guidance.TRANSPORT_NOT_DECIDED
    )
    transport_contact_name = models.CharField(max_length=100, blank=True)
    transport_contact_phone = models.CharField(max_length=20, blank=True)
    # Yes / no / partly -- never an amount.
    money_set_aside = models.CharField(max_length=10, choices=guidance.MONEY_CHOICES, blank=True)
    # A possible blood donor she has asked; compatibility is NOT verified.
    blood_donor_name = models.CharField(max_length=100, blank=True)
    blood_donor_phone = models.CharField(max_length=20, blank=True)
    companion_name = models.CharField(max_length=100, blank=True)
    companion_phone = models.CharField(max_length=20, blank=True)
    # Item codes from guidance.ITEMS she has ready.
    items_ready = models.JSONField(default=list, blank=True)
    # When she confirmed she has read the danger signs (null = not yet).
    danger_signs_read_at = models.DateTimeField(null=True, blank=True)
    # References to her own EmergencyContact rows (ids as strings), never copies:
    # a contact's details live in one place (patients/emergency_contacts.py).
    emergency_contact_ids = models.JSONField(default=list, blank=True)
    other_arrangements = models.CharField(max_length=1000, blank=True)
    # Her last change (a review save must not count as one).
    edited_at = models.DateTimeField(null=True, blank=True)

    # Her care team's review (clinicians).
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    review_note = models.CharField(max_length=1000, blank=True)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            # A plan on a pregnancy belongs to that pregnancy's hospital.
            models.CheckConstraint(
                condition=models.Q(pregnancy__isnull=True) | models.Q(organization__isnull=False),
                name="birth_plan_on_pregnancy_has_organization",
            ),
            # One draft on her account at a time (the one a new pregnancy takes).
            models.UniqueConstraint(
                fields=["user"], condition=models.Q(pregnancy__isnull=True), name="one_unattached_birth_plan_per_user"
            ),
        ]

    def __str__(self) -> str:
        return f"Birth plan ({self.pregnancy_id or 'unattached'})"

    @property
    def changed_since_review(self) -> bool:
        return self.reviewed_at is not None and self.edited_at is not None and self.edited_at > self.reviewed_at
