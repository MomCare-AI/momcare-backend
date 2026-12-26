"""Alerts — the push side of monitoring.

The attention queue is *pull*: it works only while somebody is looking at a
screen. An alert is what reaches a clinician who is not. Everything here exists
to make one guarantee auditable — that a patient who crossed a clinical
threshold was brought to a named person's attention, and that if nobody
answered, somebody more senior was told.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from momcare_platform.core.common.fields import DerivedTenantForeignKey
from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel
from momcare_platform.modules.pregnancy.alerts import escalation


def _net_reason_text(reason: dict) -> str:
    value = reason.get("value")
    shown = f"{value:g}" if isinstance(value, int | float) else str(value)
    text = f"{reason.get('label') or reason.get('metric')}: {shown} {reason.get('unit', '')}".rstrip()
    if reason.get("rule"):
        text += f" ({reason['rule']})"
    if reason.get("carried_forward"):
        text += " [carried forward]"
    return text


class Alert(UUIDPrimaryKeyModel, TimeStampedModel):
    """One episode of a patient needing attention.

    Not one row per assessment. A pregnancy has **at most one live alert per
    source** (Phase 3, D19: vitals, symptom, lab, SOS), and a worsening
    assessment sharpens that alert rather than adding another — alert fatigue
    is what kills clinical alerting systems, and two rows for the same
    deteriorating patient trains people to dismiss both.

    Only ``vitals`` alerts come from risk scoring, and only they can close on
    their own ("recovered", after sustained normal readings — D17). Symptom,
    lab and SOS alerts close only by a clinician and never change the risk level.
    """

    LEVEL_MEDIUM = "medium"
    LEVEL_HIGH = "high"

    SOURCE_VITALS = "vitals"
    SOURCE_SYMPTOM = "symptom"
    SOURCE_LAB = "lab"
    SOURCE_SOS = "sos"
    # Phase 18 (design X2, C4): an EPDS item 10 / PHQ-9 item 9 answer above
    # zero -> High. Never emailed to family (it would disclose a mental-health
    # concern); her app words it neutrally; family viewers never see it.
    SOURCE_MENTAL_HEALTH = "mental_health"
    SOURCE_CHOICES = [
        (SOURCE_VITALS, "Vitals"),
        (SOURCE_SYMPTOM, "Symptom report"),
        (SOURCE_LAB, "Lab result"),
        (SOURCE_SOS, "SOS"),
        (SOURCE_MENTAL_HEALTH, "Mental-health screening"),
    ]

    STATUS_OPEN = "open"
    STATUS_ACKNOWLEDGED = "acknowledged"
    STATUS_RESOLVED = "resolved"
    STATUS_CHOICES = [
        (STATUS_OPEN, "Open"),
        (STATUS_ACKNOWLEDGED, "Acknowledged"),
        (STATUS_RESOLVED, "Resolved"),
    ]
    # Acknowledged is deliberately not closed: someone has seen it, but the
    # patient is still outside range. Only a resolution ends the episode.
    LIVE_STATUSES = (STATUS_OPEN, STATUS_ACKNOWLEDGED)

    RESOLUTION_RECOVERED = "recovered"
    RESOLUTION_HANDLED = "handled"
    RESOLUTION_PREGNANCY_ENDED = "pregnancy_ended"
    RESOLUTION_CHOICES = [
        (RESOLUTION_RECOVERED, "Readings returned to range"),
        (RESOLUTION_HANDLED, "Handled by a clinician"),
        (RESOLUTION_PREGNANCY_ENDED, "Pregnancy ended"),
    ]

    pregnancy = models.ForeignKey(
        "patients.Pregnancy",
        on_delete=models.CASCADE,
        related_name="alerts",
    )
    # Phase 13: the hospital, copied by the database (trigger) so the RLS
    # policy reads one column; never written by the application.
    organization = DerivedTenantForeignKey(
        "organization.Organization",
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        db_index=False,  # the composite index below leads with it
        editable=False,
        related_name="+",
    )
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default=SOURCE_VITALS, db_index=True)
    # The assessment that currently justifies this alert. Updated in place when
    # the patient worsens, so the alert always points at the reason it is live
    # rather than at a stale first reading. Null only for non-vitals sources.
    assessment = models.ForeignKey(
        "monitoring.RiskAssessment",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="alerts",
    )
    # ``recorded_at`` of the newest abnormal reading behind this alert. Recovery
    # counts only Low readings recorded after it, so a late, older reading can
    # never close a newer alert (D17).
    last_trigger_recorded_at = models.DateTimeField(null=True, blank=True)
    # Raised during a 48-hour watch after a clinician resolved an earlier alert
    # (MC-013): High, and tiers 1 and 2 told together.
    raised_during_watch = models.BooleanField(default=False)
    # Phase 8: what a non-vitals alert is about, in words ("Reported danger
    # sign: Vaginal bleeding"). Vitals alerts leave it blank -- their reason is
    # the assessment's. A symptom alert names the symptom (D19) here because it
    # has no assessment to point at.
    reason_text = models.CharField(max_length=255, blank=True)
    level = models.CharField(max_length=20, db_index=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_OPEN,
        db_index=True,
    )
    tier = models.PositiveSmallIntegerField(
        default=escalation.TIER_CLINICIAN,
        help_text="How far up the ladder this alert has climbed.",
    )

    raised_at = models.DateTimeField(auto_now_add=True, db_index=True)
    # Phase 11: when the current escalation ladder started, if not at the
    # raise. A transfer hands a live alert to another hospital, whose ladder
    # starts at its own first rung from the moment she arrives -- the clock
    # the sender's staff ran down is not the receiver's. ``raised_at`` keeps
    # its meaning (when the episode began).
    ladder_started_at = models.DateTimeField(null=True, blank=True)
    last_escalated_at = models.DateTimeField(null=True, blank=True)

    acknowledged_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="alerts_acknowledged",
    )

    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="alerts_resolved",
    )
    resolution = models.CharField(max_length=30, choices=RESOLUTION_CHOICES, blank=True)

    class Meta:
        ordering = ["-raised_at"]
        indexes = [
            models.Index(fields=["status", "-raised_at"]),
            models.Index(fields=["pregnancy", "status"]),
            models.Index(fields=["organization", "status", "-raised_at"], name="alert_org_status_raised"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["pregnancy", "source"],
                condition=models.Q(status__in=("open", "acknowledged")),
                name="one_live_alert_per_pregnancy_source",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_status_display()} {self.level} alert for {self.pregnancy_id}"

    @property
    def is_live(self) -> bool:
        return self.status in self.LIVE_STATUSES

    @property
    def tier_label(self) -> str:
        return escalation.tier_label(self.tier)

    @property
    def next_escalation_at(self):
        """When this climbs next — None once acknowledged or at the top rung.

        Acknowledgement stops the clock: the point of escalating is to find
        somebody who will look, and somebody has.
        """
        if self.status != self.STATUS_OPEN:
            return None
        return escalation.next_escalation_at(self.level, self.escalation_clock_start, self.tier)

    @property
    def escalation_clock_start(self):
        """What the ladder's clock counts from: the raise, or a restart (Phase 11)."""
        return self.ladder_started_at or self.raised_at

    @property
    def reasons(self) -> list[str]:
        """Human-readable "why", newest assessment first. Since Phase 3 the
        safety net's own reasons (metric, value, rule) are the answer; older
        rows, scored before the net existed, fall back to the vital
        categories outside normal."""
        if not self.assessment_id:
            return [self.reason_text] if self.reason_text else []
        net_reasons = getattr(self.assessment, "safety_net_reasons", None) or []
        if net_reasons:
            return [_net_reason_text(r) for r in net_reasons]
        categories = self._category_reasons()
        if not categories and self.assessment is not None and self.assessment.model_level in ("medium", "high"):
            return ["Risk model: the combination of readings needs review."]
        return categories

    def _category_reasons(self) -> list[str]:
        categories = self.assessment.current_categories() if self.assessment is not None else {}
        return [
            f"{label}: {value}"
            for field_name, label in (
                ("bp_category", "Blood pressure"),
                ("temperature_category", "Temperature"),
                ("heart_rate_category", "Heart rate"),
                ("glucose_category", "Glucose"),
                ("hemoglobin_category", "Hemoglobin"),
            )
            if (value := categories.get(field_name, "")) and value != "Normal"
        ]


class AlertEvent(UUIDPrimaryKeyModel):
    """Append-only history of one alert's life.

    Escalation that is not written down is indistinguishable from escalation
    that never happened. This table is the answer to "who was told, when, and
    did anyone respond" — the question asked after something goes wrong, when
    the alert row's current state is no longer enough.
    """

    KIND_RAISED = "raised"
    KIND_WORSENED = "worsened"
    KIND_ESCALATED = "escalated"
    KIND_NOTIFIED = "notified"
    KIND_ACKNOWLEDGED = "acknowledged"
    KIND_RESOLVED = "resolved"
    # Phase 7: a family member opened the "I am with her" link from a High
    # alert email. No actor (they have no account); ``detail`` names the contact.
    KIND_FAMILY_PRESENT = "family_present"
    # Phase 8: another report (a second danger sign) folded into a live
    # non-vitals alert that already covered it -- no new episode, no re-notice.
    KIND_UPDATED = "updated"
    # Phase 11: she was transferred to another hospital while this was live;
    # the alert now belongs to that hospital's ladder, from its first rung.
    KIND_TRANSFERRED = "transferred"
    KIND_CHOICES = [
        (KIND_RAISED, "Raised"),
        (KIND_WORSENED, "Worsened"),
        (KIND_ESCALATED, "Escalated"),
        (KIND_NOTIFIED, "Notified"),
        (KIND_ACKNOWLEDGED, "Acknowledged"),
        (KIND_RESOLVED, "Resolved"),
        (KIND_FAMILY_PRESENT, "Family member with her"),
        (KIND_UPDATED, "Another report added"),
        (KIND_TRANSFERRED, "Transferred to another hospital"),
    ]

    alert = models.ForeignKey(Alert, on_delete=models.CASCADE, related_name="events")
    # Phase 13: copied by the database from the alert's own column.
    organization = DerivedTenantForeignKey(
        "organization.Organization",
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        db_index=False,  # the composite index below leads with it
        editable=False,
        related_name="+",
    )
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    tier = models.PositiveSmallIntegerField(null=True, blank=True)
    detail = models.CharField(max_length=255, blank=True)
    # Phase 3: the reading and the rule behind a raise / worsen / recovery, so
    # "every High names the reading behind it" holds in the audit trail too.
    reading = models.ForeignKey(
        "monitoring.VitalReading",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    rule = models.CharField(max_length=255, blank=True)
    # Null for anything the system did on its own — escalation has no actor,
    # and recording one would misattribute a machine decision to a person.
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["alert", "created_at"]),
            models.Index(fields=["organization", "created_at"], name="alertevent_org_created"),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} — {self.detail}"
