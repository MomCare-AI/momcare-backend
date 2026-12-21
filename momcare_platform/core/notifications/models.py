"""One notification model for everyone, the email outbox, and preferences (Phase 7).

``Notification`` used to be ``organization.Notification``: one org-wide row per
event that every hospital user shared (and marked read for everyone). It moved
here unchanged in the database (same table, same RLS policy; see migrations
0001/0002) and became per person: one row per recipient, so "read" means
"I read it", and a patient's app or, later, an NGO user can have a feed of its
own without a second model.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from momcare_platform.core.common.models import TimeStampedModel, UUIDPrimaryKeyModel


class Notification(UUIDPrimaryKeyModel, TimeStampedModel):
    """A short "something needs your attention" for one person.

    Not a compliance record (that is ``AuditLog``, ``AlertEvent``) and not an
    email (that is ``EmailOutbox``). ``notification_type`` is a plain code, so a
    new producer is a new value here, not a schema change.

    Tenancy: ``organization`` is the recipient's own (``User.organization``),
    null for someone with no hospital (a woman before enrolment, a platform
    admin). RLS on ``organization_id`` like every tenant table, so a row with no
    hospital is invisible to every hospital session; feeds always filter on
    ``recipient=request.user`` as well, and her own feed reads under
    ``bypass_rls()`` with that filter, like every ``PatientSelfView``.
    """

    TYPE_PATIENT_JOIN_REQUEST = "patient_join_request"
    TYPE_ALERT_RAISED = "alert_raised"
    TYPE_ALERT_WORSENED = "alert_worsened"
    TYPE_ALERT_ESCALATED = "alert_escalated"
    TYPE_LAB_REVIEW_PENDING = "lab_review_pending"
    TYPE_LAB_REVIEW_VERIFIED = "lab_review_verified"
    TYPE_LAB_REVIEW_REJECTED = "lab_review_rejected"
    TYPE_DOCUMENT_EXTRACTION_READY = "document_extraction_ready"
    TYPE_DEVICE_LOW_BATTERY = "device_low_battery"
    TYPE_DEVICE_OFFLINE = "device_offline"
    TYPE_CARE_PLAN_READY = "care_plan_ready"
    # Phase 8 producers; the types exist now so the apps can map them already.
    TYPE_APPOINTMENT_REMINDER = "appointment_reminder"
    TYPE_MEDICATION_REMINDER = "medication_reminder"
    # Phase 8 (clinical workflows).
    TYPE_SYMPTOM_REPORTED = "symptom_reported"
    TYPE_SYMPTOM_RECEIVED = "symptom_received"
    TYPE_MEDICATION_MISSED = "medication_missed"
    TYPE_APPOINTMENT_BOOKED = "appointment_booked"
    TYPE_APPOINTMENT_RESCHEDULED = "appointment_rescheduled"
    TYPE_APPOINTMENT_CANCELLED = "appointment_cancelled"
    TYPE_INSTRUCTION_RECEIVED = "instruction_received"
    # Phase 10A: her NGO band application was decided / a band allocated, or
    # the NGO asked for its band back.
    TYPE_BAND_APPLICATION_UPDATED = "band_application_updated"
    TYPE_BAND_RECALL_REQUESTED = "band_recall_requested"
    # Phase 10B: emergencies (an NGO is asked to respond; her case moves; the
    # hospital is asked to arrange transport), coordination notes between an
    # NGO and a hospital, and a new band application in an NGO's queue.
    TYPE_EMERGENCY_REQUESTED = "emergency_requested"
    TYPE_EMERGENCY_UPDATED = "emergency_updated"
    TYPE_EMERGENCY_UNACCEPTED = "emergency_unaccepted"
    TYPE_COORDINATION_NOTE = "coordination_note_added"
    TYPE_BAND_APPLICATION_RECEIVED = "band_application_received"
    # Phase 11: a transfer asked of a hospital; its answer (or withdrawal)
    # told to the other side; and her own notice that her hospital changed.
    TYPE_TRANSFER_REQUESTED = "patient_transfer_requested"
    TYPE_TRANSFER_UPDATED = "patient_transfer_updated"
    TYPE_HOSPITAL_CHANGED = "hospital_changed"
    # Phase 17: the clinician's task inbox and shift handovers.
    TYPE_TASK_ASSIGNED = "task_assigned"
    TYPE_HANDOVER_RECEIVED = "handover_received"
    # Phase 19: a family member she invited accepted; and, for a family member
    # following her with the alerts view and her family-alert consent, a High
    # alert was raised (never a mental-health one).
    TYPE_FAMILY_INVITE_ACCEPTED = "family_invite_accepted"
    TYPE_FAMILY_ALERT = "family_alert"
    # Phase 20: the support desk (to the platform admins; to the requester).
    TYPE_SUPPORT_TICKET_CREATED = "support_ticket_created"
    TYPE_SUPPORT_TICKET_UPDATED = "support_ticket_updated"
    # Phase 21: community referrals (an NGO's referral reached a hospital; the
    # hospital moved it on, which the NGO's portal people are told).
    TYPE_COMMUNITY_REFERRAL_RECEIVED = "community_referral_received"
    TYPE_COMMUNITY_REFERRAL_UPDATED = "community_referral_updated"
    # Phase 22: an NGO coordinator task opened by the sweep -- a supply running
    # low, a training certificate about to expire.
    TYPE_LOW_STOCK = "low_stock"
    TYPE_CERTIFICATION_EXPIRING = "certification_expiring"
    # Phase 23: a hospital's invoice was issued (to its administrators); a
    # bulk import finished (to the administrator who ran it).
    TYPE_INVOICE_ISSUED = "invoice_issued"
    TYPE_IMPORT_COMPLETED = "import_completed"
    # 21 Dec 2026 (care messaging). Never the message's text: who, and that it
    # waits (staff), or that the team wrote (her).
    TYPE_CARE_MESSAGE_RECEIVED = "care_message_received"
    TYPE_CARE_MESSAGE_URGENT = "care_message_urgent"
    TYPE_CARE_MESSAGE_REPLY = "care_message_reply"
    TYPE_CHOICES = [
        (TYPE_PATIENT_JOIN_REQUEST, "Patient join request"),
        (TYPE_ALERT_RAISED, "Alert raised"),
        (TYPE_ALERT_WORSENED, "Alert worsened"),
        (TYPE_ALERT_ESCALATED, "Alert escalated"),
        (TYPE_LAB_REVIEW_PENDING, "Lab report to review"),
        (TYPE_LAB_REVIEW_VERIFIED, "Lab report checked"),
        (TYPE_LAB_REVIEW_REJECTED, "Lab report not accepted"),
        (TYPE_DOCUMENT_EXTRACTION_READY, "Document read"),
        (TYPE_DEVICE_LOW_BATTERY, "Band battery low"),
        (TYPE_DEVICE_OFFLINE, "Band sent no data"),
        (TYPE_CARE_PLAN_READY, "Care plan ready"),
        (TYPE_APPOINTMENT_REMINDER, "Appointment reminder"),
        (TYPE_MEDICATION_REMINDER, "Medication reminder"),
        (TYPE_SYMPTOM_REPORTED, "Symptom reported"),
        (TYPE_SYMPTOM_RECEIVED, "Symptom report received"),
        (TYPE_MEDICATION_MISSED, "Medicines missed"),
        (TYPE_APPOINTMENT_BOOKED, "Appointment booked"),
        (TYPE_APPOINTMENT_RESCHEDULED, "Appointment rescheduled"),
        (TYPE_APPOINTMENT_CANCELLED, "Appointment cancelled"),
        (TYPE_INSTRUCTION_RECEIVED, "New instruction from your care team"),
        (TYPE_BAND_APPLICATION_UPDATED, "Band application updated"),
        (TYPE_BAND_RECALL_REQUESTED, "NGO asked for its band back"),
        (TYPE_EMERGENCY_REQUESTED, "Emergency transport requested"),
        (TYPE_EMERGENCY_UPDATED, "Emergency case updated"),
        (TYPE_EMERGENCY_UNACCEPTED, "No NGO accepted: arrange transport"),
        (TYPE_COORDINATION_NOTE, "New coordination note"),
        (TYPE_BAND_APPLICATION_RECEIVED, "New band application"),
        (TYPE_TRANSFER_REQUESTED, "Patient transfer requested"),
        (TYPE_TRANSFER_UPDATED, "Patient transfer updated"),
        (TYPE_HOSPITAL_CHANGED, "Your care moved to another hospital"),
        (TYPE_TASK_ASSIGNED, "Task assigned to you"),
        (TYPE_HANDOVER_RECEIVED, "Shift handover for you"),
        (TYPE_FAMILY_INVITE_ACCEPTED, "A family member accepted your invitation"),
        (TYPE_FAMILY_ALERT, "Urgent alert for someone you follow"),
        (TYPE_SUPPORT_TICKET_CREATED, "New support request"),
        (TYPE_SUPPORT_TICKET_UPDATED, "Support request updated"),
        (TYPE_COMMUNITY_REFERRAL_RECEIVED, "New community referral from an NGO"),
        (TYPE_COMMUNITY_REFERRAL_UPDATED, "Community referral updated by the hospital"),
        (TYPE_LOW_STOCK, "Supply running low"),
        (TYPE_CERTIFICATION_EXPIRING, "Training certificate expiring"),
        (TYPE_INVOICE_ISSUED, "Invoice issued"),
        (TYPE_IMPORT_COMPLETED, "Bulk import finished"),
        (TYPE_CARE_MESSAGE_RECEIVED, "New message from a patient"),
        (TYPE_CARE_MESSAGE_URGENT, "Urgent message from a patient"),
        (TYPE_CARE_MESSAGE_REPLY, "Your care team wrote to you"),
    ]

    # What the deep link opens. The client maps (kind, id) to a screen.
    TARGET_ALERT = "alert"
    TARGET_JOIN_REQUEST = "join_request"
    TARGET_LAB_REVIEW = "lab_review"
    TARGET_DOCUMENT_EXTRACTION = "document_extraction"
    TARGET_DEVICE = "device"
    TARGET_PATIENT = "patient"
    TARGET_CARE_PLAN = "care_plan"
    TARGET_APPOINTMENT = "appointment"
    TARGET_MEDICATION = "medication"
    TARGET_SYMPTOM_REPORT = "symptom_report"
    TARGET_INSTRUCTION = "instruction"
    TARGET_PREGNANCY = "pregnancy"
    TARGET_BAND_APPLICATION = "band_application"
    TARGET_EMERGENCY = "emergency"
    TARGET_BAND_LOAN = "band_loan"
    TARGET_TRANSFER = "patient_transfer"
    TARGET_TASK = "task"
    TARGET_HANDOVER = "handover"
    TARGET_FAMILY_GRANT = "family_grant"
    TARGET_SUPPORT_TICKET = "support_ticket"
    TARGET_COMMUNITY_REFERRAL = "community_referral"
    TARGET_INVOICE = "invoice"  # Phase 23
    TARGET_IMPORT_JOB = "import_job"  # Phase 23
    TARGET_CARE_MESSAGE = "care_message"  # 21 Dec 2026
    TARGET_CHOICES = [
        (TARGET_ALERT, "Alert"),
        (TARGET_JOIN_REQUEST, "Join request"),
        (TARGET_LAB_REVIEW, "Lab review"),
        (TARGET_DOCUMENT_EXTRACTION, "Document extraction"),
        (TARGET_DEVICE, "Band"),
        (TARGET_PATIENT, "Patient"),
        (TARGET_CARE_PLAN, "Care plan"),
        (TARGET_APPOINTMENT, "Appointment"),
        (TARGET_MEDICATION, "Medication"),
        (TARGET_SYMPTOM_REPORT, "Symptom report"),
        (TARGET_INSTRUCTION, "Instruction"),
        (TARGET_PREGNANCY, "Pregnancy"),
        (TARGET_BAND_APPLICATION, "Band application"),
        (TARGET_EMERGENCY, "Emergency case"),
        (TARGET_BAND_LOAN, "Band loan"),
        (TARGET_TRANSFER, "Patient transfer"),
        (TARGET_TASK, "Task"),
        (TARGET_HANDOVER, "Shift handover"),
        (TARGET_FAMILY_GRANT, "Family access"),
        (TARGET_SUPPORT_TICKET, "Support request"),
        (TARGET_COMMUNITY_REFERRAL, "Community referral"),
        (TARGET_INVOICE, "Invoice"),
        (TARGET_IMPORT_JOB, "Bulk import"),
        (TARGET_CARE_MESSAGE, "Care message"),
    ]

    # In-app types a person may mute (Phase 10B NGO settings). Emergencies and
    # alerts are never mutable: the point of them is that somebody is told.
    MUTABLE_IN_APP_TYPES = (
        TYPE_COORDINATION_NOTE,
        TYPE_BAND_APPLICATION_RECEIVED,
        # Phase 22: the task itself stays in the NGO's task list either way.
        TYPE_LOW_STOCK,
        TYPE_CERTIFICATION_EXPIRING,
    )

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )
    # Phase 10B: an NGO member's notification carries their NGO (never a
    # hospital); RLS admits it on ``app.current_ngo_id``.
    ngo = models.ForeignKey(
        "ngo.Ngo",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notifications",
    )
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    notification_type = models.CharField(max_length=50, choices=TYPE_CHOICES, db_index=True)
    message = models.CharField(max_length=255)
    target_kind = models.CharField(max_length=30, choices=TARGET_CHOICES, blank=True)
    # The target's id. Deliberately not a ForeignKey: the target model differs
    # per kind, and a notification must survive its target changing state (a
    # decided join request is still worth having been told about). Named as it
    # was before Phase 7 so the old feed's response shape is unchanged.
    related_object_id = models.UUIDField(null=True, blank=True)
    is_read = models.BooleanField(default=False, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        # The table keeps the name it had in the organization app: moving the
        # model was a state-only change, and the RLS policy stays attached.
        db_table = "organization_notification"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "is_read", "-created_at"], name="organizatio_organiz_f6910f_idx"),
            models.Index(fields=["recipient", "is_read", "-created_at"], name="notif_recipient_unread_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.recipient_id} - {self.message}"

    @property
    def target(self) -> dict | None:
        if not self.target_kind or self.related_object_id is None:
            return None
        return {"kind": self.target_kind, "id": str(self.related_object_id)}

    def mark_read(self) -> None:
        if self.is_read:
            return
        self.is_read = True
        self.read_at = timezone.now()
        self.save(update_fields=["is_read", "read_at", "updated_at"])


class NotificationPreference(UUIDPrimaryKeyModel, TimeStampedModel):
    """A staff member's email choices.

    Only non-critical email can be muted. A High alert (or its escalation) is
    critical: the whole point of the ladder is that somebody is told, so there
    is no column for it to be switched off -- the API refuses the attempt.

    Not tenant data: it is about the person, carries nothing clinical, and is
    only read or written by its own user (or by the email channel when deciding
    whether to send). No RLS, like ``PatientProfile``.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notification_preference",
    )
    # Medium-alert escalation emails, and any future non-critical email.
    email_non_critical = models.BooleanField(default=True)
    # Phase 10B: in-app types this person muted, from
    # ``Notification.MUTABLE_IN_APP_TYPES`` only (the API refuses any other).
    muted_in_app_types = models.JSONField(default=list, blank=True)

    def __str__(self) -> str:
        return f"Notification preferences of {self.user_id}"


class EmailOutbox(UUIDPrimaryKeyModel):
    """Every alert email the platform decided to send, or decided not to (P1).

    One row per (target, recipient, attempt): "sent", "failed", or skipped
    with the reason, so the alert detail can say "email sent to Dr X" or
    "email not sent: alert emails are switched off" instead of nothing.

    ``dedupe_key`` is "one email per alert per recipient": a partial unique
    index lets at most one queued-or-sent row exist per key, so a second
    attempt (an escalation, a worsening) is recorded as ``skipped_cooldown``
    and a race between two writers cannot send twice.

    The rendered body is kept only until the send is attempted, then cleared:
    the family email carries a one-time link, and the record of a delivery
    does not need the message itself.

    Tenancy: ``organization`` is the alert's hospital; RLS like every tenant
    table. The public "I am with her" link reads its row under
    ``bypass_rls()``, found only by the signed id in the token.
    """

    AUDIENCE_STAFF = "staff"
    AUDIENCE_FAMILY = "family"
    # Phase 8: her own appointment reminder, through the same safeguards.
    AUDIENCE_PATIENT = "patient"
    # Phase 13: the operator (MOMCARE_OPS_ALERT_EMAIL), e.g. "escalation has
    # stopped". No hospital: ``organization`` is NULL and only the bypass
    # (the command that writes it) reads it.
    AUDIENCE_OPS = "ops"
    AUDIENCE_CHOICES = [
        (AUDIENCE_STAFF, "Staff"),
        (AUDIENCE_FAMILY, "Family contact"),
        (AUDIENCE_PATIENT, "Patient"),
        (AUDIENCE_OPS, "Operations"),
    ]

    STATUS_QUEUED = "queued"
    STATUS_SENT = "sent"
    STATUS_FAILED = "failed"
    STATUS_SKIPPED_COOLDOWN = "skipped_cooldown"
    STATUS_SKIPPED_DISABLED = "skipped_disabled"
    STATUS_SKIPPED_NO_CONSENT = "skipped_no_consent"
    STATUS_SKIPPED_MUTED = "skipped_muted"
    STATUS_SKIPPED_NO_ADDRESS = "skipped_no_address"
    STATUS_CHOICES = [
        (STATUS_QUEUED, "Queued"),
        (STATUS_SENT, "Sent"),
        (STATUS_FAILED, "Failed"),
        (STATUS_SKIPPED_COOLDOWN, "Not sent: already emailed about this alert"),
        (STATUS_SKIPPED_DISABLED, "Not sent: alert emails are switched off"),
        (STATUS_SKIPPED_NO_CONSENT, "Not sent: no consent for family alerts"),
        (STATUS_SKIPPED_MUTED, "Not sent: muted by the recipient"),
        (STATUS_SKIPPED_NO_ADDRESS, "Not sent: no email address"),
    ]
    # The statuses that count as "already emailed" for the cooldown.
    LIVE_STATUSES = (STATUS_QUEUED, STATUS_SENT)

    organization = models.ForeignKey(
        "organization.Organization",
        on_delete=models.PROTECT,
        null=True,  # Phase 13: an operations email belongs to no hospital
        blank=True,
        related_name="email_outbox",
    )
    # What the email is about. Generic (core never imports the alerts module).
    target_kind = models.CharField(max_length=30, db_index=True)
    target_id = models.UUIDField(db_index=True)
    audience = models.CharField(max_length=10, choices=AUDIENCE_CHOICES)
    # Why: raised / worsened / escalated, shown on the alert detail.
    reason = models.CharField(max_length=30, blank=True)
    critical = models.BooleanField(default=True)
    recipient_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    recipient_contact = models.ForeignKey(
        "patients.EmergencyContact",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="emails",
    )
    # Shown on the alert as "Dr Sana Malik" or "Bilal Ahmed (husband)".
    recipient_label = models.CharField(max_length=160, blank=True)
    to_email = models.EmailField(blank=True)
    # Where it really went: the test inbox outside production (P1).
    delivered_to = models.EmailField(blank=True)
    dedupe_key = models.CharField(max_length=200, db_index=True)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, db_index=True)
    detail = models.CharField(max_length=255, blank=True)
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    # The family "I am with her" link: used once, then dead.
    presence_confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [models.Index(fields=["target_kind", "target_id", "created_at"], name="outbox_target_idx")]
        constraints = [
            models.UniqueConstraint(
                fields=["dedupe_key"],
                condition=models.Q(status__in=("queued", "sent")),
                name="one_live_email_per_dedupe_key",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.target_kind}:{self.target_id} -> {self.recipient_label or self.audience} ({self.status})"


class PushDevice(UUIDPrimaryKeyModel, TimeStampedModel):
    """A phone (or browser) that may receive push notifications for one account
    (22 Dec 2026, docs/design/2026-12-22-push-notifications-design.md).

    ``token`` is the Firebase Cloud Messaging registration token the app got
    from Firebase. It is a secret of the device: never logged, never returned
    by the API. Unique: one phone shared by two accounts (she signs out, her
    sister signs in) belongs to whoever registered it last.

    ``session`` is the sign-in that registered it, so ending that session
    (logout, "sign out of that device") ends its pushes too; revoking every
    session (password change, account closure, suspension) deactivates every
    device of the account (``core/users/sessions.py``).

    Not tenant data: about a person's phone, nothing clinical, read and written
    only by its own user (every query filters ``user=request.user``) or by the
    push channel for a notification's own recipient. No RLS, like
    ``NotificationPreference``.
    """

    PLATFORM_ANDROID = "android"
    PLATFORM_IOS = "ios"
    PLATFORM_WEB = "web"
    PLATFORM_CHOICES = [
        (PLATFORM_ANDROID, "Android"),
        (PLATFORM_IOS, "iOS"),
        (PLATFORM_WEB, "Web"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="push_devices",
    )
    session = models.ForeignKey(
        "users.AuthSession",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="push_devices",
    )
    token = models.CharField(max_length=512, unique=True)
    platform = models.CharField(max_length=10, choices=PLATFORM_CHOICES)
    app_version = models.CharField(max_length=50, blank=True)
    last_seen_at = models.DateTimeField(default=timezone.now)
    is_active = models.BooleanField(default=True)
    deactivated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "is_active"], name="push_device_user_active_idx")]

    def __str__(self) -> str:
        # Never the token.
        return f"{self.platform} device of {self.user_id} ({'active' if self.is_active else 'inactive'})"
