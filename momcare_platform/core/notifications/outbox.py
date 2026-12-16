"""The email outbox: every alert email decided, with the P1 safeguards (Phase 7).

Commit ``da94b70`` removed alert emails entirely because one Resend account is
shared by every hospital, with no separate staging backend: any alert email
sent while testing burned the quota a real emergency needs. They return here
only behind the safeguards proposal P1 lists, each of which is a check below
and a status on the outbox row:

- **off unless switched on** -- ``MOMCARE_ALERT_EMAILS_ENABLED`` (False in
  production by default): ``skipped_disabled``;
- **outside production every email goes to the test inbox** -- and if none is
  set while the mail backend really delivers, nothing is sent:
  ``skipped_disabled``;
- **one email per alert per recipient** -- ``dedupe_key`` plus a partial
  unique index: ``skipped_cooldown``;
- **family only with consent** (D22, ``family_alerts``): ``skipped_no_consent``;
- **staff may mute non-critical email**, never critical: ``skipped_muted``;
- every attempt, sent or not, is a row the alert detail shows.

Sending is after the commit (a rolled-back alert never emails), on the
``email`` queue when a broker exists, else in-process right after the commit.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from momcare_platform.core.common.mail import backend_delivers, deliver_now, redirected, test_inbox
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.notifications.models import EmailOutbox, NotificationPreference

logger = logging.getLogger(__name__)

PRESENCE_SALT = "momcare.notifications.family-presence"


def alert_email_block_reason() -> str:
    """Why alert/family emails cannot go right now, or "" when they can."""
    if not settings.MOMCARE_ALERT_EMAILS_ENABLED:
        return "Alert emails are switched off on this server."
    if not settings.MOMCARE_IS_PRODUCTION and not test_inbox() and backend_delivers():
        # P1: outside production every email goes to the test inbox. Without
        # one, a real mail backend would reach real people from a test server.
        return "No test inbox is configured outside production."
    return ""


def wants_non_critical_email(user) -> bool:
    preference = NotificationPreference.objects.filter(user=user).first()
    return preference is None or preference.email_non_critical


def _create(**fields) -> EmailOutbox:
    # The outbox row carries the alert's hospital. A producer may run inside
    # another request's tenant context or none (the escalation sweep), and RLS
    # checks an INSERT against the policy as well; this writes a row it built
    # itself and reads nothing.
    with bypass_rls():
        return EmailOutbox.objects.create(**fields)


def _attempt(
    *,
    base: dict,
    to_email: str,
    skip_status: str = "",
    skip_detail: str = "",
    render,
) -> EmailOutbox:
    """Record one attempt and, if nothing stops it, queue it.

    ``render(row)`` returns ``(subject, body)``; it gets the saved row because
    the family body carries a link signed with the row's id."""
    if skip_status:
        return _create(**base, to_email=to_email, status=skip_status, detail=skip_detail)
    if not to_email:
        return _create(**base, status=EmailOutbox.STATUS_SKIPPED_NO_ADDRESS, detail="No email address on file.")
    blocked = alert_email_block_reason()
    if blocked:
        return _create(**base, to_email=to_email, status=EmailOutbox.STATUS_SKIPPED_DISABLED, detail=blocked)
    cooldown = dict(
        **base,
        to_email=to_email,
        status=EmailOutbox.STATUS_SKIPPED_COOLDOWN,
        detail="Already emailed about this alert.",
    )
    with bypass_rls():
        already = EmailOutbox.objects.filter(
            dedupe_key=base["dedupe_key"], status__in=EmailOutbox.LIVE_STATUSES
        ).exists()
    if already:
        return _create(**cooldown)
    try:
        with transaction.atomic():
            row = _create(**base, to_email=to_email, status=EmailOutbox.STATUS_QUEUED)
    except IntegrityError:
        # Another writer queued the same email between the check and here; the
        # partial unique index is what makes "one per recipient" hold.
        return _create(**cooldown)
    subject, body = render(row)
    delivered_to, body = redirected(to_email, body)
    row.subject, row.body, row.delivered_to = subject[:200], body, delivered_to
    with bypass_rls():
        row.save(update_fields=["subject", "body", "delivered_to"])
    _schedule(row)
    return row


def _schedule(row: EmailOutbox) -> None:
    from momcare_platform.core.common.tasks import background_jobs_enabled, enqueue  # noqa: PLC0415
    from momcare_platform.core.notifications.tasks import send_outbox_email_task  # noqa: PLC0415

    if background_jobs_enabled():
        enqueue(send_outbox_email_task, str(row.pk))
    else:
        # In-process, but still only after the commit: an email about an alert
        # the transaction then rolled back must never leave.
        transaction.on_commit(lambda: deliver(row.pk))


def deliver(outbox_id) -> EmailOutbox | None:
    """Send one queued row (worker or after-commit). Never raises: a failure is
    recorded on the row, where the alert detail shows it."""
    with bypass_rls():
        row = EmailOutbox.objects.select_for_update().filter(pk=outbox_id, status=EmailOutbox.STATUS_QUEUED).first()
        if row is None:
            return None  # already sent, or a redelivered job
        try:
            deliver_now(row.subject, row.body, row.delivered_to, redirect=False)
        except Exception:  # noqa: BLE001 - recorded on the row, never raised to the caller
            logger.exception("Alert email %s could not be sent", row.pk)
            row.status = EmailOutbox.STATUS_FAILED
            row.detail = "The mail server refused the message or could not be reached."
        else:
            row.status = EmailOutbox.STATUS_SENT
            row.sent_at = timezone.now()
        # The body is needed only to send it; the family one holds a live link.
        row.body = ""
        row.save(update_fields=["status", "detail", "sent_at", "body"])
    return row


# ── Staff ─────────────────────────────────────────────────────────────────────


def send_staff_email(
    user,
    *,
    organization_id,
    target_kind: str,
    target_id,
    subject: str,
    body: str,
    reason: str = "",
    critical: bool = True,
    audience: str = EmailOutbox.AUDIENCE_STAFF,
) -> EmailOutbox:
    """One email to a user with an account (staff, or -- Phase 8 -- her own
    appointment reminder, ``audience="patient"``), with every P1 safeguard."""
    base = {
        "organization_id": organization_id,
        "target_kind": target_kind,
        "target_id": target_id,
        "audience": audience,
        "reason": reason,
        "critical": critical,
        "recipient_user": user,
        "recipient_label": (user.get_full_name() or user.email)[:160],
        # The critical (High) email has its own key (review batch 44): an alert
        # that escalated as Medium (the non-critical email) and then worsened
        # to High found the key taken, and the one email that cannot be muted
        # was skipped. At most one of each per alert per person.
        "dedupe_key": f"{target_kind}:{target_id}:user:{user.pk}" + (":critical" if critical else ""),
    }
    skip_status = skip_detail = ""
    if not critical and not wants_non_critical_email(user):
        skip_status, skip_detail = EmailOutbox.STATUS_SKIPPED_MUTED, "Muted in their notification preferences."
    return _attempt(
        base=base,
        to_email=user.email or "",
        skip_status=skip_status,
        skip_detail=skip_detail,
        render=lambda row: (subject, body),
    )


# ── Operations (Phase 13) ─────────────────────────────────────────────────────


def send_ops_email(*, to_email: str, subject: str, body: str, kind: str, cooldown: timedelta) -> EmailOutbox:
    """One email to the operator, at most one per ``kind`` per ``cooldown``.

    The cooldown is the dedupe key itself (``ops:<kind>:<time bucket>``), so two
    processes that notice the same failure at the same moment still send once
    (the partial unique index). Not behind ``MOMCARE_ALERT_EMAILS_ENABLED``:
    setting ``MOMCARE_OPS_ALERT_EMAIL`` is the switch, and the cooldown keeps it
    to a handful of emails a day. Outside production the test-inbox rule
    applies as for every other email."""
    import uuid  # noqa: PLC0415

    now = timezone.now()
    bucket = int(now.timestamp() // max(int(cooldown.total_seconds()), 60))
    base = {
        "organization_id": None,
        "target_kind": f"ops_{kind}",
        "target_id": uuid.uuid5(uuid.NAMESPACE_URL, f"momcare:ops:{kind}"),
        "audience": EmailOutbox.AUDIENCE_OPS,
        "reason": kind,
        "critical": True,
        "recipient_label": "Operations",
        "dedupe_key": f"ops:{kind}:{bucket}",
    }
    if not settings.MOMCARE_IS_PRODUCTION and not test_inbox() and backend_delivers():
        return _create(
            **base,
            to_email=to_email,
            status=EmailOutbox.STATUS_SKIPPED_DISABLED,
            detail="No test inbox is configured outside production.",
        )
    try:
        with transaction.atomic():
            row = _create(**base, to_email=to_email, status=EmailOutbox.STATUS_QUEUED)
    except IntegrityError:
        return _create(
            **base, to_email=to_email, status=EmailOutbox.STATUS_SKIPPED_COOLDOWN, detail="Already sent recently."
        )
    delivered_to, body = redirected(to_email, body)
    row.subject, row.body, row.delivered_to = subject[:200], body, delivered_to
    with bypass_rls():
        row.save(update_fields=["subject", "body", "delivered_to"])
    _schedule(row)
    return row


# ── Family ────────────────────────────────────────────────────────────────────


def send_family_email(
    contact,
    *,
    organization_id,
    target_kind: str,
    target_id,
    consented: bool,
    reason: str,
    render,
) -> EmailOutbox:
    """``render(presence_url)`` -> ``(subject, body)``. The link is minted for
    this row only, after it is saved, so it can be checked and used once."""
    label = f"{contact.name} ({contact.relation})" if contact.relation else contact.name
    base = {
        "organization_id": organization_id,
        "target_kind": target_kind,
        "target_id": target_id,
        "audience": EmailOutbox.AUDIENCE_FAMILY,
        "reason": reason,
        "critical": True,
        "recipient_contact": contact,
        "recipient_label": label[:160],
        "dedupe_key": f"{target_kind}:{target_id}:contact:{contact.pk}",
    }
    skip_status = skip_detail = ""
    if not consented:
        skip_status = EmailOutbox.STATUS_SKIPPED_NO_CONSENT
        skip_detail = "She has not agreed to family alert emails."
    return _attempt(
        base=base,
        to_email=contact.email or "",
        skip_status=skip_status,
        skip_detail=skip_detail,
        render=lambda row: render(presence_url(presence_token(row))),
    )


# ── The one-time "I am with her" link ─────────────────────────────────────────

PRESENCE_VALID = "valid"
PRESENCE_USED = "used"
PRESENCE_EXPIRED = "expired"
PRESENCE_INVALID = "invalid"


def presence_token(row: EmailOutbox) -> str:
    """Signed, not stored: it names the outbox row and nothing else (no patient
    id, no alert id, nothing readable as health data)."""
    return signing.dumps({"o": str(row.pk)}, salt=PRESENCE_SALT)


def presence_url(token: str) -> str:
    # FRONTEND_URL from settings, never the request: a Host header an attacker
    # controls must never end up inside an email.
    return f"{settings.FRONTEND_URL.rstrip('/')}/i-am-with-her?token={token}"


def presence_lifetime() -> timedelta:
    return timedelta(hours=settings.MOMCARE_PRESENCE_LINK_HOURS)


def _presence_row(token: str, *, lock: bool) -> tuple[EmailOutbox | None, str]:
    try:
        data = signing.loads(token or "", salt=PRESENCE_SALT, max_age=presence_lifetime())
    except signing.SignatureExpired:
        return None, PRESENCE_EXPIRED
    except signing.BadSignature:
        return None, PRESENCE_INVALID
    outbox_id = data.get("o") if isinstance(data, dict) else None
    if not isinstance(outbox_id, str):
        return None, PRESENCE_INVALID
    queryset = EmailOutbox.objects.filter(
        pk=outbox_id,
        audience=EmailOutbox.AUDIENCE_FAMILY,
        # Only a link that actually left: a skipped row never had one.
        status__in=(EmailOutbox.STATUS_QUEUED, EmailOutbox.STATUS_SENT),
    )
    if lock:
        # The row only: the contact is an outer join (nullable), which Postgres
        # cannot lock.
        queryset = queryset.select_for_update(of=("self",))
    try:
        row = queryset.select_related("recipient_contact").first()
    except ValueError, DjangoValidationError:
        row = None
    if row is None:
        return None, PRESENCE_INVALID
    if row.presence_confirmed_at is not None:
        return row, PRESENCE_USED
    return row, PRESENCE_VALID


def check_presence_token(token: str) -> tuple[EmailOutbox | None, str]:
    """Read-only look at a link (the page the family member lands on)."""
    with bypass_rls():
        return _presence_row(token, lock=False)


def claim_presence(token: str, *, on_claim) -> tuple[EmailOutbox | None, str]:
    """Use the link: exactly once. ``on_claim(row)`` runs inside the same
    transaction as the mark, so the alert's record and the link's state cannot
    disagree. Runs under the bypass: the caller is not signed in and has no
    hospital; the signed token is the only key, and it names one row."""
    with bypass_rls():
        row, state = _presence_row(token, lock=True)
        if state != PRESENCE_VALID or row is None:
            return row, state
        row.presence_confirmed_at = timezone.now()
        row.save(update_fields=["presence_confirmed_at"])
        on_claim(row)
    return row, PRESENCE_VALID
