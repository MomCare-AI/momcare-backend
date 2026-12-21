"""Her phone's push registration (22 Dec 2026).

``POST /api/my-push-devices/`` ``{token, platform, app_version?}`` registers (or
refreshes) the Firebase token of the phone making the call: 201 the first
time, 200 after. ``DELETE /api/my-push-devices/`` ``{token}`` stops pushes to
it: 204 always (an unknown token, or another account's, changes nothing and
says nothing).

App accounts only (``portals.APP_ONLY_ROLES``: patient, family member, NGO
field worker); a web-portal account is 403. No superuser bypass. The token is
never returned or logged. Design: docs/design/2026-12-22-push-notifications-design.md.
"""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from momcare_platform.core.notifications import push
from momcare_platform.core.notifications.models import PushDevice
from momcare_platform.core.users import sessions as auth_sessions
from momcare_platform.core.users.models import AuthSession
from momcare_platform.core.users.portals import APP_ONLY_ROLES

# FCM registration tokens are URL-safe base64 with ':' -- about 160-250 characters.
TOKEN_PATTERN = r"^[A-Za-z0-9_:.\-]+$"


class IsAppAccount(BasePermission):
    """An account whose only client is a phone app. No superuser bypass."""

    def has_permission(self, request, view) -> bool:
        user = request.user
        if not (user and user.is_authenticated):
            return False
        code = getattr(getattr(user, "role", None), "code", None)
        return code in APP_ONLY_ROLES


class PushTokenSerializer(serializers.Serializer):
    token = serializers.RegexField(TOKEN_PATTERN, max_length=512, trim_whitespace=True)


class PushDeviceRegisterSerializer(PushTokenSerializer):
    platform = serializers.ChoiceField(choices=PushDevice.PLATFORM_CHOICES)
    app_version = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")


class PushDeviceSerializer(serializers.ModelSerializer):
    """What the app gets back. Never the token."""

    class Meta:
        model = PushDevice
        fields = ["id", "platform", "app_version", "is_active", "last_seen_at", "created_at"]
        read_only_fields = fields


class MyPushDevicesView(APIView):
    permission_classes = [IsAuthenticated, IsAppAccount]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "push_devices"

    @extend_schema(
        request=PushDeviceRegisterSerializer, responses={200: PushDeviceSerializer, 201: PushDeviceSerializer}
    )
    def post(self, request):
        serializer = PushDeviceRegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        session_id = auth_sessions.session_id_from(request.auth)
        session = (
            AuthSession.objects.filter(pk=session_id, user=request.user, revoked_at__isnull=True).first()
            if session_id
            else None
        )
        device, created = _upsert(request.user, session, data)
        return Response(
            PushDeviceSerializer(device).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @extend_schema(request=PushTokenSerializer, responses={204: None})
    def delete(self, request):
        serializer = PushTokenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        push.deactivate_token(request.user, serializer.validated_data["token"])
        return Response(status=status.HTTP_204_NO_CONTENT)


def _upsert(user, session, data) -> tuple[PushDevice, bool]:
    """One row per token. The lookup is by token alone, on purpose: a phone
    whose token another account registered (a shared phone) moves to this
    account, and the other account stops receiving pushes on it."""
    fields = {
        "user": user,
        "session": session,
        "platform": data["platform"],
        "app_version": data.get("app_version", ""),
        "last_seen_at": timezone.now(),
        "is_active": True,
        "deactivated_at": None,
    }
    for _attempt in range(2):
        try:
            with transaction.atomic():
                device = PushDevice.objects.select_for_update().filter(token=data["token"]).first()
                if device is None:
                    return PushDevice.objects.create(token=data["token"], **fields), True
                for name, value in fields.items():
                    setattr(device, name, value)
                device.save()
                return device, False
        except IntegrityError:
            # Two registrations of one new token raced; the second updates.
            continue
    raise IntegrityError("push device registration raced twice")
