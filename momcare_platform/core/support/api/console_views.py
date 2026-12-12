"""The console's support desk, announcements and the platform admins' own
notification feed (Phase 20, design A5).

- ``GET /api/platform-admin/support/tickets/`` (``?status= &category=
  &priority= &assigned_to=me|none|<id> &organization= &ngo= &q=``),
  ``GET …/{id}/`` (with internal notes), ``POST …/{id}/assign/``,
  ``…/messages/`` (a reply, or ``is_internal`` note), ``…/status/``,
  ``…/redact/`` (a message's body or the subject that should never have been
  written);
- ``GET|POST /api/platform-admin/announcements/``, ``GET|PATCH …/{id}/`` (a
  draft only), ``POST …/{id}/publish/``, ``…/withdraw/``;
- ``GET /api/platform-admin/notifications/`` (+ ``unread-count/``,
  ``{id}/mark-read/``, ``mark-all-read/``): the support desk tells platform
  admins here (their accounts belong to no tenant, so no other feed shows them).

Platform admin only (``PlatformConsoleView``), audited. A ticket is never
resolved into clinical data: it names a hospital or NGO and a person, nothing
else.
"""

from __future__ import annotations

from django.conf import settings
from django.db.models import Q
from rest_framework import status
from rest_framework.response import Response

from momcare_platform.core.notifications.api.views import _FeedMixin
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.platform_admin.api.console_views import PlatformConsoleView
from momcare_platform.core.support import phi, services
from momcare_platform.core.support.api.serializers import (
    AnnouncementInputSerializer,
    AssignSerializer,
    ConsoleMessageSerializer,
    RedactSerializer,
    StatusSerializer,
)
from momcare_platform.core.support.api.views import _refused
from momcare_platform.core.support.models import Announcement, SupportMessage, SupportTicket
from momcare_platform.core.users.models import User

TICKET_NOT_FOUND = {"detail": "Support request not found."}
ANNOUNCEMENT_NOT_FOUND = {"detail": "Announcement not found."}


def _person(user) -> dict | None:
    if user is None:
        return None
    return {"id": str(user.pk), "email": user.email, "name": user.get_full_name() or user.email}


def console_message(message: SupportMessage) -> dict:
    return {
        "id": str(message.pk),
        "from_platform": message.from_platform,
        "is_internal": message.is_internal,
        "author": {"id": str(message.author_id), "name": message.author_name},
        "body": message.body,
        "created_at": message.created_at,
        "redacted": message.redacted_at is not None,
        "redacted_at": message.redacted_at,
        "redacted_by": _person(message.redacted_by),
        "redaction_reason": message.redaction_reason,
    }


def console_ticket(ticket: SupportTicket, *, messages=None) -> dict:
    body = {
        "id": str(ticket.pk),
        "reference": ticket.reference,
        "subject": ticket.subject,
        "subject_redacted": ticket.subject_redacted_at is not None,
        "category": ticket.category,
        "category_display": ticket.get_category_display(),
        "priority": ticket.priority,
        "status": ticket.status,
        "status_display": ticket.get_status_display(),
        "requester": {
            "id": str(ticket.requester_id),
            "name": ticket.requester_name,
            "email": ticket.requester_email,
            "role": ticket.requester_role,
        },
        "tenant": {
            "kind": "hospital" if ticket.organization_id else "ngo",
            "organization_id": str(ticket.organization_id) if ticket.organization_id else None,
            "ngo_id": str(ticket.ngo_id) if ticket.ngo_id else None,
            "name": ticket.tenant_name,
        },
        "assigned_to": _person(ticket.assigned_to),
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
        "last_message_at": ticket.last_message_at,
        "resolved_at": ticket.resolved_at,
        "closed_at": ticket.closed_at,
    }
    if messages is not None:
        body["messages"] = [console_message(m) for m in messages]
    return body


def _tickets():
    return SupportTicket.objects.select_related("assigned_to")


def _messages(ticket):
    return ticket.messages.select_related("redacted_by").order_by("created_at", "id")


class ConsoleTicketListView(PlatformConsoleView):
    def get(self, request):
        """Every request, newest activity first, with filters."""
        queryset = _tickets()
        params = request.query_params
        for name, field in (("status", "status"), ("category", "category"), ("priority", "priority")):
            values = [v for v in (params.get(name) or "").split(",") if v]
            if values:
                queryset = queryset.filter(**{f"{field}__in": values})
        assigned = (params.get("assigned_to") or "").strip()
        if assigned == "me":
            queryset = queryset.filter(assigned_to=request.user)
        elif assigned == "none":
            queryset = queryset.filter(assigned_to__isnull=True)
        elif assigned:
            queryset = queryset.filter(assigned_to_id=_uuid(assigned)) if _uuid(assigned) else queryset.none()
        for name in ("organization", "ngo"):
            value = (params.get(name) or "").strip()
            if value:
                queryset = queryset.filter(**{f"{name}_id": _uuid(value)}) if _uuid(value) else queryset.none()
        search = (params.get("q") or "").strip()
        if search:
            reference = search.upper().removeprefix("T-")
            condition = Q(subject__icontains=search) | Q(tenant_name__icontains=search)
            if len(reference) == 8 and all(c in "0123456789ABCDEF" for c in reference):
                condition |= Q(id__startswith=reference.lower())
            queryset = queryset.filter(condition)
        from momcare_platform.core.common.pagination import DefaultPagination  # noqa: PLC0415

        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-last_message_at", "id"), request, view=self)
        return paginator.get_paginated_response([console_ticket(t) for t in page])


class _TicketView(PlatformConsoleView):
    def ticket_or_none(self, ticket_id):
        return _tickets().filter(pk=ticket_id).first()


class ConsoleTicketDetailView(_TicketView):
    def get(self, request, ticket_id):
        ticket = self.ticket_or_none(ticket_id)
        if ticket is None:
            return Response(TICKET_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(console_ticket(ticket, messages=_messages(ticket)))


class ConsoleTicketAssignView(_TicketView):
    def post(self, request, ticket_id):
        """``assigned_to``: a platform admin's id, or null to unassign."""
        ticket = self.ticket_or_none(ticket_id)
        if ticket is None:
            return Response(TICKET_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = AssignSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        assignee = None
        if serializer.validated_data["assigned_to"] is not None:
            assignee = User.objects.filter(
                pk=serializer.validated_data["assigned_to"], role__code=settings.ROLE_PLATFORM_ADMIN, is_active=True
            ).first()
            if assignee is None:
                return Response({"assigned_to": ["Not an active platform admin."]}, status=status.HTTP_400_BAD_REQUEST)
        ticket = services.assign(ticket, assignee=assignee, by=request.user, request=request)
        return Response(console_ticket(self.ticket_or_none(ticket.pk)))


class ConsoleTicketMessageView(_TicketView):
    def post(self, request, ticket_id):
        """A reply to the requester (in-app + email; status ``waiting_on_customer``
        unless ``status`` is given) or, with ``is_internal: true``, a note only
        platform admins ever read."""
        ticket = self.ticket_or_none(ticket_id)
        if ticket is None:
            return Response(TICKET_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ConsoleMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            services.reply_as_platform(
                ticket,
                author=request.user,
                body=data["body"].strip(),
                internal=data["is_internal"],
                new_status=data.get("status"),
                request=request,
            )
        except (phi.PatientDetailsFound, services.SupportRefused) as exc:
            return _refused(exc)
        ticket = self.ticket_or_none(ticket.pk)
        return Response(console_ticket(ticket, messages=_messages(ticket)), status=status.HTTP_201_CREATED)


class ConsoleTicketStatusView(_TicketView):
    def post(self, request, ticket_id):
        """Set the status (``note`` optional, audited). A closed request
        stays closed (409 ``ticket_closed``)."""
        ticket = self.ticket_or_none(ticket_id)
        if ticket is None:
            return Response(TICKET_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = StatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            services.set_status(
                ticket,
                status=serializer.validated_data["status"],
                by=request.user,
                note=serializer.validated_data["note"],
                request=request,
            )
        except services.SupportRefused as exc:
            return _refused(exc)
        return Response(console_ticket(self.ticket_or_none(ticket.pk)))


class ConsoleTicketRedactView(_TicketView):
    def post(self, request, ticket_id):
        """Remove what should never have been written: ``message_id`` (that
        message's body) or none (the subject). ``reason`` required; audited."""
        ticket = self.ticket_or_none(ticket_id)
        if ticket is None:
            return Response(TICKET_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = RedactSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        message = None
        message_id = serializer.validated_data.get("message_id")
        if message_id is not None:
            message = ticket.messages.filter(pk=message_id).first()
            if message is None:
                return Response({"detail": "Message not found."}, status=status.HTTP_404_NOT_FOUND)
        try:
            services.redact(
                ticket, by=request.user, reason=serializer.validated_data["reason"], message=message, request=request
            )
        except services.SupportRefused as exc:
            return _refused(exc)
        ticket = self.ticket_or_none(ticket.pk)
        return Response(console_ticket(ticket, messages=_messages(ticket)))


# ── Announcements ────────────────────────────────────────────────────────────


def console_announcement(announcement: Announcement, *, dismissed: int | None = None) -> dict:
    body = {
        "id": str(announcement.pk),
        "title": announcement.title,
        "body": announcement.body,
        "severity": announcement.severity,
        "audience_portals": announcement.audience_portals,
        "audience_roles": announcement.audience_roles,
        "organization_ids": announcement.organization_ids,
        "ngo_ids": announcement.ngo_ids,
        "starts_at": announcement.starts_at,
        "ends_at": announcement.ends_at,
        "status": announcement.status,
        "status_display": announcement.get_status_display(),
        "created_by": _person(announcement.created_by),
        "created_at": announcement.created_at,
        "updated_at": announcement.updated_at,
        "published_by": _person(announcement.published_by),
        "published_at": announcement.published_at,
        "withdrawn_by": _person(announcement.withdrawn_by),
        "withdrawn_at": announcement.withdrawn_at,
        "withdraw_reason": announcement.withdraw_reason,
    }
    if dismissed is not None:
        body["dismissed_count"] = dismissed
    return body


def _announcements():
    return Announcement.objects.select_related("created_by", "published_by", "withdrawn_by")


class ConsoleAnnouncementListView(PlatformConsoleView):
    def get(self, request):
        """Every announcement, newest first (``?status=``)."""
        from momcare_platform.core.common.pagination import DefaultPagination  # noqa: PLC0415

        queryset = _announcements()
        wanted = [s for s in (request.query_params.get("status") or "").split(",") if s]
        if wanted:
            queryset = queryset.filter(status__in=wanted)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-created_at", "id"), request, view=self)
        return paginator.get_paginated_response([console_announcement(a) for a in page])

    def post(self, request):
        """A draft announcement (published separately)."""
        serializer = AnnouncementInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        announcement = Announcement.objects.create(created_by=request.user, **serializer.validated_data)
        services.audit_announcement(announcement, verb="create", by=request.user, request=request)
        return Response(console_announcement(_announcements().get(pk=announcement.pk)), status=status.HTTP_201_CREATED)


class _AnnouncementView(PlatformConsoleView):
    def announcement_or_none(self, announcement_id):
        return _announcements().filter(pk=announcement_id).first()


class ConsoleAnnouncementDetailView(_AnnouncementView):
    def get(self, request, announcement_id):
        announcement = self.announcement_or_none(announcement_id)
        if announcement is None:
            return Response(ANNOUNCEMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(console_announcement(announcement, dismissed=announcement.dismissals.count()))

    def patch(self, request, announcement_id):
        """Edit a draft (409 ``not_draft`` once published: withdraw it and
        publish a new one)."""
        # Locked: an edit racing "publish" wrote the draft status back over it.
        announcement = _announcements().select_for_update(of=("self",)).filter(pk=announcement_id).first()
        if announcement is None:
            return Response(ANNOUNCEMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if announcement.status != Announcement.STATUS_DRAFT:
            return Response(
                {"detail": "Only a draft can be edited.", "code": "not_draft"}, status=status.HTTP_409_CONFLICT
            )
        serializer = AnnouncementInputSerializer(announcement, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        for name, value in serializer.validated_data.items():
            setattr(announcement, name, value)
        announcement.save(update_fields=[*serializer.validated_data, "updated_at"])
        services.audit_announcement(announcement, verb="update", by=request.user, request=request)
        return Response(console_announcement(self.announcement_or_none(announcement.pk)))


class ConsoleAnnouncementPublishView(_AnnouncementView):
    def post(self, request, announcement_id):
        announcement = self.announcement_or_none(announcement_id)
        if announcement is None:
            return Response(ANNOUNCEMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            services.publish_announcement(announcement, by=request.user, request=request)
        except services.SupportRefused as exc:
            return _refused(exc)
        return Response(console_announcement(self.announcement_or_none(announcement.pk)))


class ConsoleAnnouncementWithdrawView(_AnnouncementView):
    def post(self, request, announcement_id):
        announcement = self.announcement_or_none(announcement_id)
        if announcement is None:
            return Response(ANNOUNCEMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        reason = request.data.get("reason") or ""
        if not isinstance(reason, str) or len(reason) > 500:
            return Response({"reason": ["Text of at most 500 characters."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            services.withdraw_announcement(announcement, by=request.user, reason=reason, request=request)
        except services.SupportRefused as exc:
            return _refused(exc)
        return Response(console_announcement(self.announcement_or_none(announcement.pk)))


# ── The platform admins' own notification feed ──────────────────────────────


class PlatformFeedView(_FeedMixin, PlatformConsoleView):
    """The caller's own rows (``recipient=request.user``), inside the
    console's bypass: a platform admin's notifications belong to no tenant."""

    def mine(self):
        return Notification.objects.filter(recipient=self.request.user)


class PlatformNotificationListView(PlatformFeedView):
    def get(self, request):
        return self.list_response(request)


class PlatformNotificationUnreadCountView(PlatformFeedView):
    def get(self, request):
        return self.unread_response()


class PlatformNotificationMarkReadView(PlatformFeedView):
    def post(self, request, notification_id):
        return self.mark_read_response(notification_id)


class PlatformNotificationMarkAllReadView(PlatformFeedView):
    def post(self, request):
        return self.mark_all_response()


def _uuid(value):
    import uuid  # noqa: PLC0415

    try:
        return uuid.UUID(str(value))
    except ValueError, TypeError, AttributeError:
        return None
