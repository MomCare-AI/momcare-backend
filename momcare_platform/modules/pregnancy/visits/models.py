"""The structured antenatal visit (Phase 16, design C2).

One row per face-to-face antenatal contact: the measurements a clinician
takes at the booking-form level (weight, fundal height, fetal heart, movements,
presentation, oedema, urine dipstick) and a link to the reading its vitals
became. **One reading path** (design X3): BP, heart rate, temperature, SpO2,
breathing rate, haemoglobin and glucose taken at the visit are saved through
``vitals.services.record_manual_reading`` -- the same function as the staff
reading endpoint -- so they are scored and alerted on exactly like any other
manual reading. Nothing on this table feeds the risk engine.

Tenancy: ``organization`` is copied from her patient row when the visit is
written (Phase 8 style; RLS on it, ``visits.0002``); views scope through
``pregnancy__patient__location__organization`` like the other pregnancy apps.
Moved with her record on a transfer (``transfers.services._DENORMALISED``).

Never deleted. Editable by clinicians for 24 hours (not the linked reading,
which is immutable like every reading), read-only after that.
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel
from momcare_platform.modules.pregnancy.delivery import catalogue as pnc

EDIT_WINDOW = timedelta(hours=24)


class ClinicalVisit(UUIDPrimaryKeyModel, TimeStampedModel):
    KIND_ANC = "anc"
    # Phase 18 (design C3): a postnatal contact. Same table, same reading
    # path for its vitals; its own findings below. Needs a recorded birth.
    KIND_PNC = "pnc"
    KIND_CHOICES = [(KIND_ANC, "Antenatal visit"), (KIND_PNC, "Postnatal visit")]

    MOVEMENTS_FELT = "felt"
    MOVEMENTS_REDUCED = "reduced"
    MOVEMENTS_ABSENT = "absent"
    MOVEMENTS_NOT_ASKED = "not_asked"
    MOVEMENT_CHOICES = [
        (MOVEMENTS_FELT, "Felt as usual"),
        (MOVEMENTS_REDUCED, "Reduced"),
        (MOVEMENTS_ABSENT, "Absent"),
        (MOVEMENTS_NOT_ASKED, "Not asked"),
    ]

    PRESENTATION_CHOICES = [
        ("cephalic", "Cephalic"),
        ("breech", "Breech"),
        ("transverse", "Transverse"),
        ("unknown", "Unknown"),
    ]
    # From 36 weeks, when presentation starts to matter for the birth plan.
    PRESENTATION_FROM_WEEK = 36

    OEDEMA_CHOICES = [
        ("none", "None"),
        ("feet_ankles", "Feet and ankles"),
        ("legs", "Legs"),
        ("face_or_generalised", "Face or generalised"),
    ]

    DIPSTICK_NOT_TESTED = "not_tested"
    DIPSTICK_CHOICES = [
        ("negative", "Negative"),
        ("trace", "Trace"),
        ("1+", "1+"),
        ("2+", "2+"),
        ("3+", "3+"),
        ("4+", "4+"),
        (DIPSTICK_NOT_TESTED, "Not tested"),
    ]
    DIPSTICK_POSITIVE = ("1+", "2+", "3+", "4+")

    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="clinical_visits")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="clinical_visits")
    location = models.ForeignKey("locations.Location", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=KIND_ANC, db_index=True)
    visited_at = models.DateTimeField(db_index=True)
    # Which WHO 2016 contact (1-8) this visit is. Defaulted from the
    # gestational age at the visit (contacts.py); the clinician may change it.
    contact_number = models.PositiveSmallIntegerField(null=True, blank=True)
    # Saving a visit for a booked appointment marks it completed (through the
    # appointments service).
    appointment = models.ForeignKey(
        "appointments.Appointment", on_delete=models.PROTECT, null=True, blank=True, related_name="clinical_visits"
    )
    # The reading the visit's vitals became. No database constraint, like the
    # band calibration's reading link: inbound FKs block partitioning the
    # readings table (Phase 13), and a reading is never deleted.
    reading = models.ForeignKey(
        "monitoring.VitalReading",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_constraint=False,
    )

    weight_kg = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    fundal_height_cm = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    fetal_heart_rate_bpm = models.PositiveSmallIntegerField(null=True, blank=True)
    fetal_heart_not_heard = models.BooleanField(default=False)
    fetal_movements = models.CharField(max_length=10, choices=MOVEMENT_CHOICES, default=MOVEMENTS_NOT_ASKED)
    presentation = models.CharField(max_length=12, choices=PRESENTATION_CHOICES, blank=True)
    # Blank = not examined (never read as "none").
    oedema = models.CharField(max_length=20, choices=OEDEMA_CHOICES, blank=True)
    urine_protein = models.CharField(max_length=10, choices=DIPSTICK_CHOICES, default=DIPSTICK_NOT_TESTED)
    urine_glucose = models.CharField(max_length=10, choices=DIPSTICK_CHOICES, default=DIPSTICK_NOT_TESTED)
    # Keyed by the WHO ANC contact checklist codes (Phase 17, C1:
    # ``schedule.CHECKLIST``), each answered done / not_done / declined /
    # not_applicable; the API refuses any other key or answer.
    checklist = models.JSONField(default=dict, blank=True)
    notes = models.TextField(blank=True)

    # ── Postnatal contact (kind=pnc, Phase 18, design C3) ─────────────────────
    # Her findings (blank = not examined, never read as normal), each baby's
    # check, and family-planning counselling -- a record of what was discussed
    # and what she chose, never a prescription.
    uterus = models.CharField(max_length=20, choices=pnc.UTERUS_CHOICES, blank=True)
    lochia = models.CharField(max_length=20, choices=pnc.LOCHIA_CHOICES, blank=True)
    perineum = models.CharField(max_length=25, choices=pnc.PERINEUM_CHOICES, blank=True)
    breasts = models.CharField(max_length=20, choices=pnc.BREAST_CHOICES, blank=True)
    breastfeeding = models.CharField(max_length=25, choices=pnc.FEEDING_CHOICES, blank=True)
    mood = models.CharField(max_length=15, choices=pnc.MOOD_CHOICES, blank=True)
    # [{newborn, weight_g, feeding, cord, jaundice, danger_signs_checked,
    #   danger_signs_found}] -- one per baby of hers, validated by the API.
    newborn_checks = models.JSONField(default=list, blank=True)
    fp_counselling_done = models.BooleanField(default=False)
    fp_method_chosen = models.CharField(max_length=25, choices=pnc.FP_METHOD_CHOICES, blank=True)

    # NOT NULL author: after a transfer the reading hospital may not see this
    # user (Phase 11 rule) -- prefetch it, never select_related.
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-visited_at"]
        indexes = [
            models.Index(fields=["pregnancy", "-visited_at"]),
            models.Index(fields=["organization", "visited_at"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(contact_number__isnull=True)
                | models.Q(contact_number__gte=1, contact_number__lte=8),
                name="visit_contact_number_1_to_8",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} {self.visited_at:%Y-%m-%d} ({self.pregnancy_id})"

    @property
    def editable_until(self):
        return (self.created_at or timezone.now()) + EDIT_WINDOW

    @property
    def is_editable(self) -> bool:
        return timezone.now() < self.editable_until
