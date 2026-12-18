"""The support desk and announcements (Phase 20, design A5).

Tickets: the requester's side (``open_ticket``, ``reply_as_requester``,
``close_by_requester``) runs in the requester's tenant session; the console's
side (``reply_as_platform``, ``set_status``, ``assign``, ``redact``) runs in
the console's bypass. Every console action writes ``PlatformAuditLog`` (target
``support_ticket``; the metadata never carries the text). Notifications are
in-app (``support_ticket_created`` to the platform admins,
``support_ticket_updated`` to the other side); a public reply from the
platform also emails the requester (template ``support_ticket_reply``: the
reference and subject only, never the message).
"""

from __future__ import annotations

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.support import phi
from momcare_platform.core.support.models import Announcement, SupportMessage, SupportTicket

PLATFORM_AUTHOR = "MomCare support"


class SupportRefused(Exception):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _audit(*, actor, action: str, ticket=None, announcement=None, note: str = "", metadata=None, request=None):
    from momcare_platform.core.platform_admin import audit  # noqa: PLC0415
    from momcare_platform.core.platform_admin.models import PlatformAuditLog  # noqa: PLC0415

    if ticket is not None:
        target_type, target_id, label = PlatformAuditLog.TARGET_SUPPORT_TICKET, ticket.pk, ticket.reference
    else:
        target_type, target_id, label = PlatformAuditLog.TARGET_ANNOUNCEMENT, announcement.pk, announcement.title
    audit.record(
        actor=actor,
        action=action,
        target_type=target_type,
        target_id=target_id,
        target_label=label,
        organization=getattr(ticket, "organization", None) if ticket is not None else None,
        note=note,
        metadata=metadata or {},
        request=request,
    )


def platform_admins():
    """Every active platform admin. Read under the bypass: their accounts
    belong to no tenant, so a hospital or NGO session cannot see them."""
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    with bypass_rls():
        return list(User.objects.filter(role__code=settings.ROLE_PLATFORM_ADMIN, is_active=True))


def _name(user) -> str:
    return (user.get_full_name() or user.email)[:200]


# ── The requester's side ─────────────────────────────────────────────────────


@transaction.atomic
def open_ticket(*, requester, subject: str, category: str, priority: str, body: str) -> SupportTicket:
    phi.screen([subject, body], organization_id=requester.organization_id)
    if requester.organization_id:
        tenant = {"organization_id": requester.organization_id, "tenant_name": requester.organization.name}
    else:
        tenant = {"ngo_id": requester.ngo_id, "tenant_name": requester.ngo.name}
    now = timezone.now()
    ticket = SupportTicket.objects.create(
        requester=requester,
        requester_name=_name(requester),
        requester_email=requester.email,
        requester_role=requester.role_code or "",
        subject=subject,
        category=category,
        priority=priority,
        last_message_at=now,
        **tenant,
    )
    SupportMessage.objects.create(
        ticket=ticket,
        organization_id=ticket.organization_id,
        ngo_id=ticket.ngo_id,
        author=requester,
        author_name=_name(requester),
        body=body,
        created_at=now,
    )
    notify(
        platform_admins(),
        notification_type=Notification.TYPE_SUPPORT_TICKET_CREATED,
        text=f"New support request {ticket.reference} from {ticket.tenant_name} ({ticket.get_category_display()}).",
        target_kind=Notification.TARGET_SUPPORT_TICKET,
        target_id=ticket.pk,
    )
    return ticket


def _locked_ticket(ticket: SupportTicket) -> SupportTicket:
    return SupportTicket.objects.select_for_update().get(pk=ticket.pk)


@transaction.atomic
def reply_as_requester(ticket: SupportTicket, *, author, body: str) -> SupportMessage:
    ticket = _locked_ticket(ticket)
    if ticket.is_closed:
        raise SupportRefused("ticket_closed", "This request is closed; open a new one.")
    phi.screen([body], organization_id=ticket.organization_id)
    now = timezone.now()
    message = SupportMessage.objects.create(
        ticket=ticket,
        organization_id=ticket.organization_id,
        ngo_id=ticket.ngo_id,
        author=author,
        author_name=_name(author),
        body=body,
        created_at=now,
    )
    ticket.status = SupportTicket.STATUS_WAITING_ON_PLATFORM
    ticket.resolved_at = None
    ticket.last_message_at = now
    ticket.save(update_fields=["status", "resolved_at", "last_message_at", "updated_at"])
    # Its assignee, or every platform admin while nobody has taken it.
    # Review batch 63: an assignee deactivated (or no longer a platform admin)
    # since taking it was told alone, i.e. nobody; every admin is told then.
    recipients = []
    if ticket.assigned_to_id:
        with bypass_rls():
            recipients = list(
                type(author).objects.filter(
                    pk=ticket.assigned_to_id, is_active=True, role__code=settings.ROLE_PLATFORM_ADMIN
                )
            )
    if not recipients:
        recipients = platform_admins()
    notify(
        recipients,
        notification_type=Notification.TYPE_SUPPORT_TICKET_UPDATED,
        text=f"Reply on support request {ticket.reference} from {ticket.tenant_name}.",
        target_kind=Notification.TARGET_SUPPORT_TICKET,
        target_id=ticket.pk,
    )
    return message


@transaction.atomic
def close_by_requester(ticket: SupportTicket, *, by) -> SupportTicket:
    ticket = _locked_ticket(ticket)
    if ticket.is_closed:
        raise SupportRefused("ticket_closed", "This request is already closed.")
    ticket.status = SupportTicket.STATUS_CLOSED
    ticket.closed_at = timezone.now()
    ticket.save(update_fields=["status", "closed_at", "updated_at"])
    return ticket


# ── The console's side ───────────────────────────────────────────────────────


def _tell_requester(ticket: SupportTicket, text: str, *, email: bool) -> None:
    from momcare_platform.core.common.mail import send_template  # noqa: PLC0415

    requester = ticket.requester
    # Review batch 63: a requester who has since moved to another hospital or
    # NGO can no longer open the ticket (404), so is not sent its subject.
    if (
        not requester.is_active
        or requester.organization_id != ticket.organization_id
        or requester.ngo_id != ticket.ngo_id
    ):
        return
    notify(
        [requester],
        notification_type=Notification.TYPE_SUPPORT_TICKET_UPDATED,
        text=text,
        target_kind=Notification.TARGET_SUPPORT_TICKET,
        target_id=ticket.pk,
    )
    if email:
        send_template(
            "support_ticket_reply",
            {
                "first_name": requester.first_name or "there",
                "ticket_reference": ticket.reference,
                "ticket_subject": ticket.subject,
                "portal_url": settings.FRONTEND_URL,
            },
            requester.email,
        )


@transaction.atomic
def reply_as_platform(
    ticket: SupportTicket, *, author, body: str, internal: bool = False, new_status: str | None = None, request=None
) -> SupportMessage:
    ticket = _locked_ticket(ticket)
    if ticket.is_closed:
        raise SupportRefused("ticket_closed", "This request is closed.")
    phi.screen([body])
    now = timezone.now()
    message = SupportMessage.objects.create(
        ticket=ticket,
        organization_id=ticket.organization_id,
        ngo_id=ticket.ngo_id,
        author=author,
        author_name=_name(author),
        from_platform=True,
        is_internal=internal,
        body=body,
        created_at=now,
    )
    if not internal:
        ticket.status = new_status or SupportTicket.STATUS_WAITING_ON_CUSTOMER
        ticket.last_message_at = now
        _stamp(ticket, now)
        ticket.save(update_fields=["status", "last_message_at", "resolved_at", "closed_at", "updated_at"])
    _audit(
        actor=author,
        action="support.note" if internal else "support.reply",
        ticket=ticket,
        metadata={"message_id": str(message.pk), "status": ticket.status},
        request=request,
    )
    if not internal:
        _tell_requester(ticket, f"MomCare support replied to your request {ticket.reference}.", email=True)
    return message


def _stamp(ticket: SupportTicket, now) -> None:
    if ticket.status == SupportTicket.STATUS_RESOLVED:
        ticket.resolved_at = ticket.resolved_at or now
    elif ticket.status != SupportTicket.STATUS_CLOSED:
        ticket.resolved_at = None
    if ticket.status == SupportTicket.STATUS_CLOSED:
        ticket.closed_at = now


@transaction.atomic
def set_status(ticket: SupportTicket, *, status: str, by, note: str = "", request=None) -> SupportTicket:
    ticket = _locked_ticket(ticket)
    if ticket.is_closed:
        raise SupportRefused("ticket_closed", "A closed request stays closed; the requester opens a new one.")
    previous = ticket.status
    ticket.status = status
    _stamp(ticket, timezone.now())
    ticket.save(update_fields=["status", "resolved_at", "closed_at", "updated_at"])
    _audit(
        actor=by,
        action="support.status",
        ticket=ticket,
        note=note,
        metadata={"from": previous, "to": status},
        request=request,
    )
    if status in (SupportTicket.STATUS_RESOLVED, SupportTicket.STATUS_CLOSED) and previous != status:
        _tell_requester(
            ticket,
            f"Your support request {ticket.reference} was marked {ticket.get_status_display().lower()}.",
            email=False,
        )
    return ticket


@transaction.atomic
def assign(ticket: SupportTicket, *, assignee, by, request=None) -> SupportTicket:
    ticket = _locked_ticket(ticket)
    ticket.assigned_to = assignee
    ticket.save(update_fields=["assigned_to", "updated_at"])
    _audit(
        actor=by,
        action="support.assign",
        ticket=ticket,
        metadata={"assigned_to": str(assignee.pk) if assignee else None},
        request=request,
    )
    return ticket


@transaction.atomic
def redact(ticket: SupportTicket, *, by, reason: str, message: SupportMessage | None = None, request=None):
    """Replace a message's body (or the ticket's subject) that should never
    have been written -- patient details that slipped past the screen. The
    one change the database lets a message take, once."""
    now = timezone.now()
    if message is not None:
        # Locked and re-read: a second redaction at the same moment hit the
        # message trigger (a 500), not this 409.
        message = SupportMessage.objects.select_for_update().get(pk=message.pk)
        if message.redacted_at is not None:
            raise SupportRefused("already_redacted", "This message was already redacted.")
        message.body = SupportMessage.BODY_REDACTED
        message.redacted_at = now
        message.redacted_by = by
        message.redaction_reason = reason[:500]
        message.save(update_fields=["body", "redacted_at", "redacted_by", "redaction_reason"])
        what: dict = {"message_id": str(message.pk)}
    else:
        ticket = _locked_ticket(ticket)
        if ticket.subject_redacted_at is not None:
            # Review batch 51: guarded like a message's -- a second call
            # replaced the first redaction's time and wrote a second audit row.
            raise SupportRefused("already_redacted", "This subject was already redacted.")
        ticket.subject = SupportTicket.SUBJECT_REDACTED
        ticket.subject_redacted_at = now
        ticket.save(update_fields=["subject", "subject_redacted_at", "updated_at"])
        what = {"subject": True}
    _audit(actor=by, action="support.redact", ticket=ticket, note=reason, metadata=what, request=request)
    return message or ticket


# ── Announcements ────────────────────────────────────────────────────────────


def visible_announcements(user, *, now=None):
    """The published announcements aimed at ``user`` right now, not dismissed:
    their portal; their role when the announcement names roles; their hospital
    or NGO when it names any. Platform content: computed on read, no fan-out."""
    from django.db.models import Q  # noqa: PLC0415

    from momcare_platform.core.users.portals import portal_or_none  # noqa: PLC0415

    now = now or timezone.now()
    portal = portal_or_none(user)
    if portal is None:
        return Announcement.objects.none()
    role = getattr(user, "role_code", None) or ""
    # Each list narrows only its own kind of tenant (review batch 61): "every
    # hospital and NGO N" (hospital + ngo portals, ngo_ids=[N]) reached no
    # hospital, because a hospital caller needed BOTH lists empty.
    if getattr(user, "organization_id", None):
        tenant = Q(organization_ids=[]) | Q(organization_ids__contains=[str(user.organization_id)])
    elif getattr(user, "ngo_id", None):
        tenant = Q(ngo_ids=[]) | Q(ngo_ids__contains=[str(user.ngo_id)])
    else:
        tenant = Q(organization_ids=[], ngo_ids=[])
    return (
        Announcement.objects.filter(status=Announcement.STATUS_PUBLISHED, audience_portals__contains=[portal])
        .filter(Q(starts_at__isnull=True) | Q(starts_at__lte=now))
        .filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now))
        .filter(Q(audience_roles=[]) | Q(audience_roles__contains=[role]))
        .filter(tenant)
        .exclude(dismissals__user=user)
    )


@transaction.atomic
def publish_announcement(announcement: Announcement, *, by, request=None) -> Announcement:
    announcement = Announcement.objects.select_for_update().get(pk=announcement.pk)
    if announcement.status != Announcement.STATUS_DRAFT:
        raise SupportRefused("not_draft", "Only a draft announcement can be published.")
    now = timezone.now()
    if announcement.ends_at is not None and announcement.ends_at <= now:
        raise SupportRefused("already_ended", "Its end time has passed; change it first.", status=400)
    announcement.status = Announcement.STATUS_PUBLISHED
    announcement.published_by = by
    announcement.published_at = now
    announcement.starts_at = announcement.starts_at or now
    announcement.save(update_fields=["status", "published_by", "published_at", "starts_at", "updated_at"])
    _audit(actor=by, action="announcement.publish", announcement=announcement, request=request)
    return announcement


@transaction.atomic
def withdraw_announcement(announcement: Announcement, *, by, reason: str = "", request=None) -> Announcement:
    announcement = Announcement.objects.select_for_update().get(pk=announcement.pk)
    if announcement.status != Announcement.STATUS_PUBLISHED:
        raise SupportRefused("not_published", "Only a published announcement can be withdrawn.")
    announcement.status = Announcement.STATUS_WITHDRAWN
    announcement.withdrawn_by = by
    announcement.withdrawn_at = timezone.now()
    announcement.withdraw_reason = reason[:500]
    announcement.save(update_fields=["status", "withdrawn_by", "withdrawn_at", "withdraw_reason", "updated_at"])
    _audit(actor=by, action="announcement.withdraw", announcement=announcement, note=reason, request=request)
    return announcement


def audit_announcement(announcement: Announcement, *, verb: str, by, request=None) -> None:
    _audit(actor=by, action=f"announcement.{verb}", announcement=announcement, request=request)
