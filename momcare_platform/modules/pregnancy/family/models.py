"""Family member access (Phase 19, design P4).

A ``FamilyAccessGrant`` lets one person she invites read up to five fixed,
read-only views of her pregnancy (``SCOPES``) -- never readings, risk, labs,
documents, notes, care plans, screenings or any id of her record.

Who: ``patient_user`` is her app account; ``family_user`` the follower's
account -- a passwordless ``family_member`` account made for the invitation,
or an existing account of that address when it is a family member's or a
patient's (a patient may follow a relative; one account has one tenant, so a
staff or NGO address is refused). The account is linked when she invites (so
the invitation token is bound to it and a refused address is refused at once),
but nothing is readable until the invitation is accepted (``active``).

Status: ``pending`` (invited) -> ``active`` (accepted) -> ``revoked`` (by her,
by withdrawing her ``family_access`` consent, or by closing her account). A
pending invitation whose link has expired reads as ``expired`` (derived; she
may re-send it).

Tenancy: **user-keyed, no RLS** -- not tenant data (it names two accounts and
a list of view names, nothing clinical), like ``AuthSession``. Every query
filters ``patient_user=request.user`` (her side) or ``family_user=request.user``
(theirs); the family payloads are built under the bypass from that one grant
(``payloads.py``). Not moved by a transfer (no organization column).
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel

SCOPE_PREGNANCY_PROGRESS = "pregnancy_progress"
SCOPE_APPOINTMENTS = "appointments"
SCOPE_BIRTH_PLAN = "birth_plan"
SCOPE_ALERTS = "alerts"
SCOPE_EMERGENCY = "emergency"
SCOPE_CHOICES = [
    (SCOPE_PREGNANCY_PROGRESS, "How far along she is (or 'after the birth')"),
    (SCOPE_APPOINTMENTS, "Her upcoming appointments (time, place, type)"),
    (SCOPE_BIRTH_PLAN, "Her birth plan"),
    (SCOPE_ALERTS, "Her alert history in plain words (never a mental-health alert)"),
    (SCOPE_EMERGENCY, "An open emergency (SOS) and her hospital's phone"),
]
SCOPES = tuple(code for code, _ in SCOPE_CHOICES)


class FamilyAccessGrant(UUIDPrimaryKeyModel, TimeStampedModel):
    STATUS_PENDING = "pending"
    STATUS_ACTIVE = "active"
    STATUS_REVOKED = "revoked"
    # Derived only (a pending invitation past its link's lifetime).
    STATUS_EXPIRED = "expired"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Invited"),
        (STATUS_ACTIVE, "Active"),
        (STATUS_REVOKED, "Revoked"),
    ]
    LIVE_STATUSES = (STATUS_PENDING, STATUS_ACTIVE)

    REVOKED_BY_HER = "her_choice"
    REVOKED_CONSENT_WITHDRAWN = "consent_withdrawn"
    REVOKED_ACCOUNT_CLOSED = "account_closed"
    REVOKE_REASON_CHOICES = [
        (REVOKED_BY_HER, "She revoked it"),
        (REVOKED_CONSENT_WITHDRAWN, "She withdrew her family-access consent"),
        (REVOKED_ACCOUNT_CLOSED, "An account was closed"),
    ]

    patient_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="family_grants_given"
    )
    family_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="family_grants_received"
    )
    invite_email = models.EmailField()
    name = models.CharField(max_length=100)
    relation = models.CharField(max_length=50)
    # The emergency contact she picked them from (optional; details copied).
    emergency_contact = models.ForeignKey(
        "patients.EmergencyContact", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    scopes = models.JSONField(default=list)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    invited_at = models.DateTimeField(default=timezone.now)
    accepted_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    revoke_reason = models.CharField(max_length=20, choices=REVOKE_REASON_CHOICES, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # One live invitation or grant per follower per woman.
            models.UniqueConstraint(
                fields=["patient_user", "family_user"],
                condition=models.Q(status__in=("pending", "active")),
                name="one_live_family_grant_per_pair",
            ),
            models.CheckConstraint(
                condition=~models.Q(patient_user=models.F("family_user")), name="family_grant_not_to_herself"
            ),
        ]
        indexes = [models.Index(fields=["family_user", "status"]), models.Index(fields=["patient_user", "status"])]

    def __str__(self) -> str:
        return f"Family access {self.name} ({self.status})"

    @property
    def invite_expires_at(self):
        return self.invited_at + timedelta(hours=settings.MOMCARE_FAMILY_INVITE_HOURS)

    @property
    def effective_status(self) -> str:
        if self.status == self.STATUS_PENDING and timezone.now() >= self.invite_expires_at:
            return self.STATUS_EXPIRED
        return self.status

    @property
    def is_live(self) -> bool:
        return self.status in self.LIVE_STATUSES
