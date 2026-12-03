"""My sessions: the devices signed in to this account (Phase 4).

Every query here starts from ``AuthSession.objects.filter(user=request.user)``
(``MySessionsMixin.my_sessions``). The table has no row-level security -- a
session holds no clinical data and is keyed by the user, not a hospital -- so
that filter is the whole protection: another user's session id resolves to
nothing and answers 404, exactly like another hospital's record.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.users import auth_events
from momcare_platform.core.users import sessions as auth_sessions
from momcare_platform.core.users.models import AuthEvent, AuthSession


class AuthSessionSerializer(serializers.ModelSerializer):
    is_current = serializers.SerializerMethodField()
    is_active = serializers.BooleanField(read_only=True)

    class Meta:
        model = AuthSession
        fields = [
            "id",
            "client_type",
            "device_name",
            "platform",
            "app_version",
            "user_agent",
            "created_at",
            "last_used_at",
            "expires_at",
            "is_active",
            "is_current",
            "revoked_at",
            "revoked_reason",
        ]
        read_only_fields = fields

    def get_is_current(self, obj) -> bool:
        return str(obj.pk) == self.context.get("current_session_id")


class MySessionsMixin:
    permission_classes = [IsAuthenticated]

    def my_sessions(self, request):
        return AuthSession.objects.filter(user=request.user)

    def current_session_id(self, request) -> str | None:
        return auth_sessions.session_id_from(request.auth)


class MySessionListView(MySessionsMixin, APIView):
    """GET /api/auth/sessions/ -- active sessions, newest use first.
    ``?include_revoked=true`` adds the ended ones (with when and why)."""

    def get(self, request):
        sessions = self.my_sessions(request)
        if request.query_params.get("include_revoked", "").lower() not in ("true", "1", "yes"):
            sessions = sessions.filter(revoked_at__isnull=True)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(sessions.order_by("-last_used_at"), request, view=self)
        context = {"current_session_id": self.current_session_id(request)}
        return paginator.get_paginated_response(AuthSessionSerializer(page, many=True, context=context).data)


class MySessionRevokeView(MySessionsMixin, APIView):
    """POST /api/auth/sessions/{id}/revoke/ -- sign one device out."""

    def post(self, request, auth_session_id):
        try:
            session = self.my_sessions(request).get(pk=auth_session_id)
        except AuthSession.DoesNotExist, DjangoValidationError, ValueError:
            return Response({"detail": "Session not found."}, status=status.HTTP_404_NOT_FOUND)
        changed = auth_sessions.revoke(session, AuthSession.REVOKED_BY_USER)
        if changed:
            auth_events.record(AuthEvent.KIND_SESSION_REVOKED, request=request, user=request.user, reason="one_device")
        context = {"current_session_id": self.current_session_id(request)}
        return Response(
            {
                "detail": "Session signed out." if changed else "This session was already signed out.",
                "session": AuthSessionSerializer(session, context=context).data,
            },
        )


class MySessionRevokeAllView(MySessionsMixin, APIView):
    """POST /api/auth/sessions/revoke-all/ -- sign out everywhere.

    ``{"keep_current": true}`` keeps the device making the call signed in
    ("sign out of all other devices"); by default it ends too."""

    def post(self, request):
        keep_current = request.data.get("keep_current", False) if hasattr(request.data, "get") else False
        if not isinstance(keep_current, bool):
            return Response({"keep_current": ["Must be true or false."]}, status=status.HTTP_400_BAD_REQUEST)
        current = self.current_session_id(request) if keep_current else None
        count = auth_sessions.revoke_all(request.user, AuthSession.REVOKED_ALL, except_session_id=current)
        if count:
            auth_events.record(AuthEvent.KIND_SESSION_REVOKED, request=request, user=request.user, reason="everywhere")
        return Response({"detail": "Signed out.", "revoked": count, "kept_current": bool(current)})
