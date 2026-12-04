"""The support desk and announcements for hospitals, NGOs and every app
(Phase 20, design A5).

Support (hospital staff and NGO members):
``GET|POST /api/support/tickets/``, ``GET /api/support/tickets/{id}/``,
``POST …/{id}/messages/``, ``POST …/{id}/close/``. Scoped to the caller's
tenant first (their hospital, or their NGO), then to what their role may see:
a hospital or NGO **admin** sees every request of their tenant, anyone else
only their own. Another tenant's ticket, or a colleague's for a non-admin, is
404. Never an internal note, never who at MomCare handles it.

Announcements (any signed-in account): ``GET /api/announcements/`` -- the
published ones aimed at the caller now -- and ``POST /api/announcements/{id}/
dismiss/``.
"""

from __future__ import annotations

from django.conf import settings
from rest_framework import status
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import NGO_ROLE_CODES, user_role_code
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin, OrganizationScopedQuerysetMixin
from momcare_platform.core.support import phi, services
from momcare_platform.core.support.api.serializers import (
    NO_PATIENT_DETAILS,
    MessageSerializer,
    TicketCreateSerializer,
)
from momcare_platform.core.support.models import Announcement, AnnouncementDismissal, SupportMessage, SupportTicket

TICKET_NOT_FOUND = {"detail": "Support request not found."}
ANNOUNCEMENT_NOT_FOUND = {"detail": "Announcement not found."}
HOSPITAL_STAFF = frozenset(
    {settings.ROLE_HOSPITAL_ADMIN, settings.ROLE_PROVIDER, settings.ROLE_NURSE, settings.ROLE_CARE_MANAGER}
)
TENANT_ADMINS = frozenset({settings.ROLE_HOSPITAL_ADMIN, settings.ROLE_NGO_ADMIN})


class IsSupportRequester(BasePermission):
    """Hospital staff of a hospital, or an NGO's admin or coordinator. Not
    patients, family members or field workers (their questions go to their
    hospital or NGO), not platform admins (they answer in the console)."""

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not (user and user.is_authenticated):
            return False
        role = user_role_code(user)
        if role in HOSPITAL_STAFF:
            return user.organization_id is not None
        return role in NGO_ROLE_CODES and getattr(user, "ngo_id", None) is not None


def _refused(exc) -> Response:
    if isinstance(exc, phi.PatientDetailsFound):
        return Response(
            {"detail": str(exc), "code": "possible_patient_details", "found": exc.kinds},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return Response({"detail": exc.message, "code": exc.code}, status=exc.status)


def message_payload(message: SupportMessage) -> dict:
    return {
        "id": str(message.pk),
        "from_platform": message.from_platform,
        # Who at MomCare wrote it is not the tenant's business: the team answers.
        "author_name": services.PLATFORM_AUTHOR if message.from_platform else message.author_name,
        "body": message.body,
        "redacted": message.redacted_at is not None,
        "created_at": message.created_at,
    }


def ticket_payload(ticket: SupportTicket, user, *, messages=None) -> dict:
    body = {
        "id": str(ticket.pk),
        "reference": ticket.reference,
        "subject": ticket.subject,
        "category": ticket.category,
        "category_display": ticket.get_category_display(),
        "priority": ticket.priority,
        "priority_display": ticket.get_priority_display(),
        "status": ticket.status,
        "status_display": ticket.get_status_display(),
        "requester": {
            "name": ticket.requester_name,
            "email": ticket.requester_email,
            "is_me": ticket.requester_id == user.pk,
        },
        "tenant": {"kind": "hospital" if ticket.organization_id else "ngo", "name": ticket.tenant_name},
        "assigned": ticket.assigned_to_id is not None,
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
        "last_message_at": ticket.last_message_at,
        "resolved_at": ticket.resolved_at,
        "closed_at": ticket.closed_at,
        "notice": NO_PATIENT_DETAILS,
    }
    if messages is not None:
        body["messages"] = [message_payload(m) for m in messages]
    return body


class TenantSupportView(OrganizationScopedQuerysetMixin, NgoScopedQuerysetMixin, APIView):
    """Scoped to the caller's tenant before any lookup (mixins + RLS)."""

    permission_classes = [IsAuthenticated, IsSupportRequester]

    def tickets(self):
        user = self.request.user
        queryset = SupportTicket.objects.all()
        if user.organization_id is not None:
            queryset = self.scope_to_organization(queryset)
        else:
            queryset = self.scope_to_ngo(queryset)
        if user_role_code(user) not in TENANT_ADMINS:
            queryset = queryset.filter(requester=user)
        return queryset

    def ticket_or_none(self, ticket_id) -> SupportTicket | None:
        return self.tickets().filter(pk=ticket_id).first()


class TicketListCreateView(TenantSupportView):
    def get(self, request):
        """The tenant's requests (admins) or the caller's own, newest activity
        first. ``?status=`` (comma-separated), ``?mine=true``."""
        queryset = self.tickets()
        wanted = [s for s in (request.query_params.get("status") or "").split(",") if s]
        if wanted:
            queryset = queryset.filter(status__in=wanted)
        if (request.query_params.get("mine") or "").lower() in ("1", "true", "yes"):
            queryset = queryset.filter(requester=request.user)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-last_message_at", "id"), request, view=self)
        response = paginator.get_paginated_response([ticket_payload(t, request.user) for t in page])
        response.data["notice"] = NO_PATIENT_DETAILS
        return response

    def post(self, request):
        """Open a request. Required: ``subject``, ``category``, ``body``,
        ``confirm_no_patient_details: true``; optional ``priority``."""
        serializer = TicketCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            ticket = services.open_ticket(
                requester=request.user,
                subject=data["subject"],
                category=data["category"],
                priority=data["priority"],
                body=data["body"].strip(),
            )
        except phi.PatientDetailsFound as exc:
            return _refused(exc)
        messages = ticket.messages.filter(is_internal=False).order_by("created_at")
        return Response(ticket_payload(ticket, request.user, messages=messages), status=status.HTTP_201_CREATED)


class TicketDetailView(TenantSupportView):
    def get(self, request, ticket_id):
        ticket = self.ticket_or_none(ticket_id)
        if ticket is None:
            return Response(TICKET_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        messages = ticket.messages.filter(is_internal=False).order_by("created_at", "id")
        return Response(ticket_payload(ticket, request.user, messages=messages))


class TicketMessageView(TenantSupportView):
    def post(self, request, ticket_id):
        """Add a message (the request goes back to MomCare: waiting on
        platform; a resolved one reopens). 409 ``ticket_closed``."""
        ticket = self.ticket_or_none(ticket_id)
        if ticket is None:
            return Response(TICKET_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = MessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            services.reply_as_requester(ticket, author=request.user, body=serializer.validated_data["body"].strip())
        except (phi.PatientDetailsFound, services.SupportRefused) as exc:
            return _refused(exc)
        ticket.refresh_from_db()
        messages = ticket.messages.filter(is_internal=False).order_by("created_at", "id")
        return Response(ticket_payload(ticket, request.user, messages=messages), status=status.HTTP_201_CREATED)


class TicketCloseView(TenantSupportView):
    def post(self, request, ticket_id):
        ticket = self.ticket_or_none(ticket_id)
        if ticket is None:
            return Response(TICKET_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            ticket = services.close_by_requester(ticket, by=request.user)
        except services.SupportRefused as exc:
            return _refused(exc)
        return Response(ticket_payload(ticket, request.user))


# ── Announcements ────────────────────────────────────────────────────────────


def announcement_payload(announcement: Announcement) -> dict:
    return {
        "id": str(announcement.pk),
        "title": announcement.title,
        "body": announcement.body,
        "severity": announcement.severity,
        "severity_display": announcement.get_severity_display(),
        "starts_at": announcement.starts_at,
        "ends_at": announcement.ends_at,
        "published_at": announcement.published_at,
    }


class AnnouncementListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        """Published announcements aimed at me now (not dismissed), newest
        first. Platform content: no tenant data in it."""
        queryset = services.visible_announcements(request.user).order_by("-starts_at", "id")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([announcement_payload(a) for a in page])


class AnnouncementDismissView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, announcement_id):
        """Hide one for me (idempotent). 404 if it is not aimed at me."""
        announcement = services.visible_announcements(request.user).filter(pk=announcement_id).first()
        if announcement is None:
            already = AnnouncementDismissal.objects.filter(announcement_id=announcement_id, user=request.user)
            if already.exists():
                return Response({"id": str(announcement_id), "dismissed": True})
            return Response(ANNOUNCEMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        AnnouncementDismissal.objects.get_or_create(announcement=announcement, user=request.user)
        return Response({"id": str(announcement.pk), "dismissed": True})
