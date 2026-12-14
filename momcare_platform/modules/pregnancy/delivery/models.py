"""The birth and the newborn (Phase 18, design C3).

``BirthRecord`` (one per pregnancy) marks the change of the episode's phase
from antenatal to postnatal (design X1): the pregnancy stays ``active``
through the postnatal weeks, so her app, band, readings, alerts and care team
keep working after the birth, and ``phase`` is derived from this row
(``core/common/obstetrics.py``), never stored.

``Newborn`` (one per baby) is a record of the birth, **not a patient**: no
readings, risk or alerts of its own (D27). A danger sign she reports about her
baby raises a symptom alert on *her* pregnancy.

Tenancy: ``organization`` is copied from her patient when the row is written
(Phase 8 style; RLS on it, ``delivery.0002``); views scope through
``pregnancy__patient__location__organization``. Both tables move with her record
on a transfer (``transfers.services._DENORMALISED``).

Editable by clinicians for 72 hours after the birth record is saved, read-only
after that; never deleted (records are never physically deleted).
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel
from momcare_platform.modules.pregnancy.delivery import catalogue

EDIT_WINDOW = timedelta(hours=72)


class BirthRecord(UUIDPrimaryKeyModel, TimeStampedModel):
    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="birth_records")
    # The reverse accessor ``pregnancy.birth_record`` is what
    # ``Pregnancy.phase`` reads (select_related on lists).
    pregnancy = models.OneToOneField("patients.Pregnancy", on_delete=models.PROTECT, related_name="birth_record")
    delivered_at = models.DateTimeField(db_index=True)
    place = models.CharField(max_length=20, choices=catalogue.PLACE_CHOICES)
    # Named only when she gave birth at another facility.
    facility_name = models.CharField(max_length=200, blank=True)
    mode = models.CharField(max_length=25, choices=catalogue.MODE_CHOICES)
    estimated_blood_loss_ml = models.PositiveIntegerField(null=True, blank=True)
    # Codes from catalogue.COMPLICATION_CHOICES; "other" needs complications_other.
    complications = models.JSONField(default=list, blank=True)
    complications_other = models.CharField(max_length=255, blank=True)
    attended_by = models.CharField(max_length=30, choices=catalogue.ATTENDED_BY_CHOICES, default="unknown")
    notes = models.TextField(blank=True)
    # NOT NULL author: prefetched, never joined (Phase 11 rule).
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-delivered_at"]
        indexes = [models.Index(fields=["organization", "delivered_at"])]

    def __str__(self) -> str:
        return f"Birth {self.delivered_at:%Y-%m-%d} ({self.pregnancy_id})"

    @property
    def delivered_on(self):
        """The birth's calendar day where she was cared for (her branch's zone,
        else her hospital's, else UTC). The server's zone is UTC: a birth at
        02:00 in Pakistan was filed the day before -- its postnatal day, its
        gestational age at birth and the episode's outcome date all one off."""
        from momcare_platform.core.common.timezones import resolve_location_tz  # noqa: PLC0415

        zone = resolve_location_tz(self.pregnancy.patient.location)
        return timezone.localtime(self.delivered_at, zone).date()

    @property
    def editable_until(self):
        return (self.created_at or timezone.now()) + EDIT_WINDOW

    @property
    def is_editable(self) -> bool:
        return timezone.now() < self.editable_until

    @property
    def is_caesarean(self) -> bool:
        return self.mode in catalogue.CAESAREAN_MODES


class Newborn(UUIDPrimaryKeyModel, TimeStampedModel):
    organization = models.ForeignKey("organization.Organization", on_delete=models.PROTECT, related_name="+")
    pregnancy = models.ForeignKey("patients.Pregnancy", on_delete=models.PROTECT, related_name="newborns")
    birth_record = models.ForeignKey(BirthRecord, on_delete=models.PROTECT, related_name="newborns")
    # 1 for a single baby; twins 1 and 2 in birth order.
    order = models.PositiveSmallIntegerField(default=1)
    outcome = models.CharField(max_length=25, choices=catalogue.OUTCOME_CHOICES)
    sex = models.CharField(max_length=15, choices=catalogue.SEX_CHOICES, blank=True)
    birth_weight_g = models.PositiveIntegerField(null=True, blank=True)
    apgar_1 = models.PositiveSmallIntegerField(null=True, blank=True)
    apgar_5 = models.PositiveSmallIntegerField(null=True, blank=True)
    resuscitated = models.CharField(max_length=10, choices=catalogue.TRI_STATE, default=catalogue.UNKNOWN)
    # Live births only (blank otherwise).
    breastfed_within_1h = models.CharField(max_length=10, choices=catalogue.TRI_STATE, blank=True)
    # {code: given | not_given | unknown} for catalogue.BIRTH_DOSES; live births only.
    birth_doses = models.JSONField(default=dict, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["birth_record", "order"]
        constraints = [
            models.UniqueConstraint(fields=["birth_record", "order"], name="one_newborn_per_birth_order"),
            models.CheckConstraint(
                condition=models.Q(order__gte=1, order__lte=catalogue.MAX_NEWBORNS), name="newborn_order_1_to_6"
            ),
            models.CheckConstraint(
                condition=(models.Q(apgar_1__isnull=True) | models.Q(apgar_1__lte=10))
                & (models.Q(apgar_5__isnull=True) | models.Q(apgar_5__lte=10)),
                name="newborn_apgar_0_to_10",
            ),
        ]

    def __str__(self) -> str:
        return f"Newborn {self.order} of {self.birth_record_id} ({self.outcome})"

    @property
    def born_alive(self) -> bool:
        return self.outcome in catalogue.BORN_ALIVE_OUTCOMES
