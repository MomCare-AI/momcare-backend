"""Notification feeds (Phase 7).

Staff (web): ``/api/notifications/`` -- list (``?is_read=``, ``?type=``),
``unread-count/``, ``{id}/mark-read/``, ``mark-all-read/``, ``preferences/``.
Patient (app): ``/api/my-notifications/`` -- the same four reads/writes.

Both feeds are the caller's own rows only: every query filters on
``recipient=request.user``, so somebody else's notification id is a 404 like
any id that does not exist. The staff feed is also tenant-scoped (mixin + RLS).
Her feed reads under ``bypass_rls()`` with the recipient filter doing the
security work, like every ``PatientSelfView``: before enrolment her rows have
no hospital, so a tenant session could not see them.

``/api/organization/me/notifications/`` (and its ``mark-read``) predate Phase
7; the live portal's bell calls them. They are aliases of the staff feed, with
the old response shape (``unread_count`` in the list body).
"""

from __future__ import annotations

import importlib
from contextlib import nullcontext

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsFamilyMember, IsHospitalStaff, IsNgoMember, IsPatient
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin, OrganizationScopedQuerysetMixin
from momcare_platform.core.notifications.api.serializers import (
    NgoNotificationPreferenceSerializer,
    NotificationPreferenceSerializer,
    NotificationSerializer,
)
from momcare_platform.core.notifications.models import Notification, NotificationPreference

NOT_FOUND = {"detail": "Notification not found."}
_TRUE = ("1", "true", "yes")


class _FeedMixin:
    """The four feed operations, over ``self.mine()`` inside ``self.scope()``."""

    def scope(self):
        return nullcontext()

    def mine(self):  # pragma: no cover - overridden
        raise NotImplementedError

    def filtered(self, request):
        queryset = self.mine()
        is_read = request.query_params.get("is_read")
        if is_read not in (None, ""):
            queryset = queryset.filter(is_read=is_read.lower() in _TRUE)
        kind = request.query_params.get("type")
        if kind:
            queryset = queryset.filter(notification_type__in=[k for k in kind.split(",") if k])
        return queryset

    def list_response(self, request):
        with self.scope():
            unread = self.mine().filter(is_read=False).count()
            paginator = DefaultPagination()
            page = paginator.paginate_queryset(
                self.filtered(request).order_by("-created_at", "id"), request, view=self
            )
            body = paginator.get_paginated_response(NotificationSerializer(page, many=True).data)
        # The badge count: always the true unread total, whatever the filter.
        body.data["unread_count"] = unread
        return body

    def unread_response(self):
        with self.scope():
            return Response({"unread_count": self.mine().filter(is_read=False).count()})

    def mark_read_response(self, notification_id):
        with self.scope():
            try:
                notification = self.mine().get(pk=notification_id)
            except Notification.DoesNotExist, DjangoValidationError, ValueError:
                return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
            notification.mark_read()
            return Response(NotificationSerializer(notification).data)

    def mark_all_response(self):
        with self.scope():
            marked = (
                self.mine()
                .filter(is_read=False)
                .update(is_read=True, read_at=timezone.now(), updated_at=timezone.now())
            )
        return Response({"marked": marked, "unread_count": 0})


# ── Staff (web) ───────────────────────────────────────────────────────────────


class StaffFeedView(_FeedMixin, OrganizationScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "organization"

    def mine(self):
        return self.scope_to_organization(Notification.objects.filter(recipient=self.request.user))


class NotificationListView(StaffFeedView):
    def get(self, request):
        return self.list_response(request)


class NotificationUnreadCountView(StaffFeedView):
    def get(self, request):
        return self.unread_response()


class NotificationMarkReadView(StaffFeedView):
    def post(self, request, notification_id):
        return self.mark_read_response(notification_id)


class NotificationMarkAllReadView(StaffFeedView):
    def post(self, request):
        return self.mark_all_response()


class NotificationPreferenceView(APIView):
    """Her or his own email choices. Not tenant data (see the model)."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def _preference(self, request):
        preference, _ = NotificationPreference.objects.get_or_create(user=request.user)
        return preference

    def get(self, request):
        return Response(NotificationPreferenceSerializer(self._preference(request)).data)

    def patch(self, request):
        serializer = NotificationPreferenceSerializer(self._preference(request), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    put = patch


# ── Patient (app) ─────────────────────────────────────────────────────────────


class MyFeedView(_FeedMixin, APIView):
    # Phase 19: a family member's app reads its own feed here too (the in-app
    # "urgent alert for someone you follow"); every row is the caller's own.
    permission_classes = [IsAuthenticated, IsPatient | IsFamilyMember]

    def scope(self):
        return bypass_rls()

    def mine(self):
        rows = Notification.objects.filter(recipient=self.request.user)
        if (
            self.request.user.role_code != settings.ROLE_FAMILY_MEMBER
            and not rows.filter(notification_type=Notification.TYPE_FAMILY_ALERT).exists()
        ):
            return rows
        # A notice about someone they follow is a family read like any other
        # (review batch 44): once the grant is revoked, her consent withdrawn
        # or her account closed, the old notices no longer show. They are
        # kept, never deleted, and show again if access is given again.
        family = importlib.import_module("momcare_platform.modules.pregnancy.family.services")
        open_grants = [g.pk for g in family.viewer_grants(self.request.user)]
        return rows.exclude(
            Q(notification_type=Notification.TYPE_FAMILY_ALERT) & ~Q(related_object_id__in=open_grants)
        )


class MyNotificationListView(MyFeedView):
    def get(self, request):
        return self.list_response(request)


class MyNotificationUnreadCountView(MyFeedView):
    def get(self, request):
        return self.unread_response()


class MyNotificationMarkReadView(MyFeedView):
    def post(self, request, notification_id):
        return self.mark_read_response(notification_id)


class MyNotificationMarkAllReadView(MyFeedView):
    def post(self, request):
        return self.mark_all_response()


class MyNotificationDeleteView(MyFeedView):
    """``DELETE /api/my-notifications/{id}/``: she removes one notice from her own feed
    (11 Dec 2026, asked for by the app). Only the notice: the alert, its events, the
    email outbox and her alert history are untouched -- a notification is not a
    clinical or audit row, and read ones are pruned anyway. Someone else's id or an
    unknown one is 404."""

    def delete(self, request, notification_id):
        with self.scope():
            try:
                deleted, _ = self.mine().filter(pk=notification_id).delete()
            except DjangoValidationError, ValueError:
                deleted = 0
        if not deleted:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)


# ── NGO members (Phase 10B) ───────────────────────────────────────────────────


class NgoFeedView(_FeedMixin, NgoScopedQuerysetMixin, APIView):
    """``/api/ngo/notifications/``: the member's own rows, scoped to their NGO
    (mixin + RLS on ``app.current_ngo_id``)."""

    permission_classes = [IsAuthenticated, IsNgoMember]
    ngo_lookup = "ngo"

    def mine(self):
        return self.scope_to_ngo(Notification.objects.filter(recipient=self.request.user))


class NgoNotificationListView(NgoFeedView):
    def get(self, request):
        return self.list_response(request)


class NgoNotificationUnreadCountView(NgoFeedView):
    def get(self, request):
        return self.unread_response()


class NgoNotificationMarkReadView(NgoFeedView):
    def post(self, request, notification_id):
        return self.mark_read_response(notification_id)


class NgoNotificationMarkAllReadView(NgoFeedView):
    def post(self, request):
        return self.mark_all_response()


class NgoNotificationPreferenceView(APIView):
    """``GET/PATCH /api/ngo/notification-preferences/`` -- the member's own
    muted in-app types (not tenant data: about one person)."""

    permission_classes = [IsAuthenticated, IsNgoMember]

    def _preference(self, request):
        preference, _ = NotificationPreference.objects.get_or_create(user=request.user)
        return preference

    def get(self, request):
        return Response(NgoNotificationPreferenceSerializer(self._preference(request)).data)

    def patch(self, request):
        serializer = NgoNotificationPreferenceSerializer(self._preference(request), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    put = patch
