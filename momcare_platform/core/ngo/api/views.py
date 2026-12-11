"""The NGO's own portal endpoints (profile, members, service areas), the public
application form, and the area directory her app uses to find an NGO (Phase 10A).

**Tenancy.** Every portal view composes ``NgoScopedQuerysetMixin``: lookups are
scoped to the caller's NGO first, so another NGO's id is a 404. Underneath,
``TenantAwareJWTAuthentication`` has set only ``app.current_ngo_id`` for this
request; every hospital table is fail-closed for it.
"""

from __future__ import annotations

from typing import ClassVar

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status
from rest_framework.authentication import BaseAuthentication
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.mail import EmailOutcome
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.parsers import SafeJSONParser
from momcare_platform.core.common.permissions import IsNgoAdmin, IsNgoMember
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin
from momcare_platform.core.common.throttling import AUTH_THROTTLES
from momcare_platform.core.ngo import emails, services
from momcare_platform.core.ngo.api.serializers import (
    MemberInviteSerializer,
    MemberSerializer,
    NgoApplicationSerializer,
    NgoProfileSerializer,
    NgoProfileUpdateSerializer,
    ServiceAreaCreateSerializer,
    ServiceAreaSerializer,
)
from momcare_platform.core.ngo.models import Ngo, NgoDocument, NgoServiceArea
from momcare_platform.core.users.models import User

MEMBER_NOT_FOUND = {"detail": "Member not found."}
AREA_NOT_FOUND = {"detail": "Service area not found."}
DOCUMENT_FIELDS = [code for code, _ in NgoDocument.TYPE_CHOICES]


def error_response(exc: services.NgoError) -> Response:
    body: dict = {"detail": str(exc), "code": exc.code}
    if exc.field:
        body[exc.field] = [str(exc)]
    return Response(body, status=exc.status)


# ── Public application ──────────────────────────────────────────────────────


@method_decorator(csrf_exempt, name="dispatch")
class NgoApplicationView(APIView):
    """``POST /api/ngo-applications/`` -- the public, multipart NGO application.

    Creates a *pending* application and nothing else: no account, no tokens.
    The NGO's admin account is created only when the platform team verifies it.
    Throttled like the other credential-adjacent public endpoints."""

    authentication_classes: ClassVar[list[type[BaseAuthentication]]] = []
    permission_classes = [AllowAny]
    parser_classes = [MultiPartParser, FormParser, SafeJSONParser]
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        serializer = NgoApplicationSerializer(data=request.data)
        errors: dict = {}
        if not serializer.is_valid():
            errors.update(serializer.errors)
        files = {name: request.FILES[name] for name in DOCUMENT_FIELDS if name in request.FILES}
        missing = [t for t in NgoDocument.REQUIRED_TYPES if t not in files]
        for doc_type in missing:
            errors[doc_type] = ["Upload this document before submitting."]
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)
        try:
            ngo = services.submit_application(
                serializer.ngo_fields(), files, serializer.validated_data["service_areas"]
            )
        except services.NgoError as exc:
            return error_response(exc)
        return Response(
            {
                "detail": "Application received. MomCare will review your documents and email you.",
                "id": str(ngo.pk),
                "status": ngo.status,
                "name": ngo.name,
                "email": ngo.rep_email,
                "documents": sorted(files),
            },
            status=status.HTTP_201_CREATED,
        )


# ── The area directory (her app) ────────────────────────────────────────────


class NgoDirectoryView(APIView):
    """``GET /api/ngos/?admin1=<id>&admin2=<id>`` -- verified NGOs that run a
    band programme in this area: name and badge only (any signed-in account;
    her app shows it on "Apply for a Band"). Read through the bypass: an NGO is
    no hospital's data, and only verified ones are listed."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        admin1 = request.query_params.get("admin1")
        admin2 = request.query_params.get("admin2") or None
        if not (admin1 and admin1.isdecimal()) or (admin2 and not admin2.isdecimal()):
            return Response(
                {"admin1": ["Choose a province / state (and optionally a district) by id."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        with bypass_rls():
            rows = [
                {"id": str(ngo.pk), "name": ngo.name, "badge": ngo.badge, "website": ngo.website}
                for ngo in services.covering_ngos(admin1_id=int(admin1), admin2_id=int(admin2) if admin2 else None)
            ]
        return Response({"count": len(rows), "results": rows})


# ── NGO portal ──────────────────────────────────────────────────────────────


class NgoPortalView(NgoScopedQuerysetMixin, APIView):
    """Base for the NGO portal: an NGO admin or coordinator, scoped to their NGO."""

    permission_classes = [IsAuthenticated, IsNgoMember]

    def my_ngo(self) -> Ngo:
        return Ngo.objects.get(pk=self.request.user.ngo_id)


class NgoProfileView(NgoPortalView):
    """``GET /api/ngo/profile/`` -- the NGO's own card: name, badge, status.
    ``PATCH {email?, phone?, website?, address?}`` (NGO admin, Phase 10B):
    contact details only. The name, registration and representative are what
    MomCare verified, so they change only through the platform team."""

    def get_permissions(self):
        if self.request.method == "PATCH":
            return [IsAuthenticated(), IsNgoAdmin()]
        return super().get_permissions()

    def get(self, request):
        return Response(NgoProfileSerializer(self.my_ngo()).data)

    def patch(self, request):
        ngo = self.my_ngo()
        serializer = NgoProfileUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        fields = []
        for field, value in serializer.validated_data.items():
            setattr(ngo, field, value.strip() if isinstance(value, str) else value)
            fields.append(field)
        if fields:
            ngo.save(update_fields=[*fields, "updated_at"])
        return Response(NgoProfileSerializer(ngo).data)


class NgoSettingsView(NgoPortalView):
    """``GET /api/ngo/settings/`` -- the settings page in one call: the
    profile, the caller's own notification preferences, and the members
    summary with the link to manage them (Phase 10B)."""

    def get(self, request):
        from momcare_platform.core.notifications.api.serializers import (  # noqa: PLC0415
            NgoNotificationPreferenceSerializer,
        )
        from momcare_platform.core.notifications.models import NotificationPreference  # noqa: PLC0415

        preference, _ = NotificationPreference.objects.get_or_create(user=request.user)
        members = self.scope_to_ngo(User.objects.all())
        return Response(
            {
                "profile": NgoProfileSerializer(self.my_ngo()).data,
                "profile_editable": request.user.role_code == settings.ROLE_NGO_ADMIN,
                "notification_preferences": NgoNotificationPreferenceSerializer(preference).data,
                "members": {
                    "active": members.filter(is_active=True).count(),
                    "deactivated": members.filter(is_active=False).count(),
                    "manage_url": "/api/ngo/members/",
                    "can_manage": request.user.role_code == settings.ROLE_NGO_ADMIN,
                },
            }
        )


class NgoMemberBase(NgoPortalView):
    ngo_lookup = "ngo"

    def members(self):
        return self.scope_to_ngo(User.objects.all()).select_related("role")

    def get_member(self, member_id):
        try:
            return self.members().get(pk=member_id)
        except User.DoesNotExist, DjangoValidationError, ValueError:
            return None


class MemberListView(NgoMemberBase):
    """``GET /api/ngo/members/`` (any member) -- ``?is_active=``, ``?role=``;
    ``POST`` (NGO admin) invites a coordinator or another admin."""

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticated(), IsNgoAdmin()]
        return super().get_permissions()

    def get(self, request):
        queryset = self.members().order_by("first_name", "last_name", "email")
        active = request.query_params.get("is_active")
        if active in ("true", "false"):
            queryset = queryset.filter(is_active=active == "true")
        if request.query_params.get("role"):
            queryset = queryset.filter(role__code=request.query_params["role"])
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(MemberSerializer(page, many=True).data)

    def post(self, request):
        serializer = MemberInviteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        ngo = self.my_ngo()
        try:
            member = services.invite_member(
                ngo,
                email=data["email"],
                first_name=data["first_name"],
                last_name=data.get("last_name", ""),
                phone=data.get("phone"),
                role_code=data["role"],
            )
        except services.NgoError as exc:
            return error_response(exc)
        outcome = emails.send_member_invitation(member, ngo)
        return Response(
            {**MemberSerializer(member).data, "email_sent": bool(outcome), "email_status": outcome.value},
            status=status.HTTP_201_CREATED,
        )


class MemberDetailView(NgoMemberBase):
    def get(self, request, member_id):
        member = self.get_member(member_id)
        if member is None:
            return Response(MEMBER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(MemberSerializer(member).data)


class MemberActionView(NgoMemberBase):
    """``POST /api/ngo/members/{id}/resend-invite|deactivate|reactivate/`` (NGO admin)."""

    permission_classes = [IsAuthenticated, IsNgoAdmin]
    member_action = ""

    def post(self, request, member_id):
        member = self.get_member(member_id)
        if member is None:
            return Response(MEMBER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            if self.member_action == "deactivate":
                ended = services.deactivate_member(member, by=request.user)
                return Response({**MemberSerializer(member).data, "sessions_ended": ended})
            if self.member_action == "reactivate":
                services.reactivate_member(member)
                return Response(MemberSerializer(member).data)
        except services.NgoError as exc:
            return error_response(exc)
        # resend-invite
        if not member.requires_password_reset:
            return Response(
                {"detail": "This member has already activated their account. They can use Forgot password."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not member.is_active:
            return Response(
                {"detail": "This member is deactivated. Reactivate them before resending the invitation."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        outcome = emails.send_member_invitation(member, self.my_ngo())
        detail = {
            EmailOutcome.SENT: "Invitation sent.",
            EmailOutcome.QUEUED: "Invitation is being sent.",
            EmailOutcome.FAILED: "The invitation email could not be sent. Try again.",
        }[outcome]
        return Response(
            {
                "detail": detail,
                "email_sent": bool(outcome),
                "email_status": outcome.value,
                "expires_in_hours": emails.invite_hours(),
            }
        )


class ServiceAreaListView(NgoPortalView):
    """``GET /api/ngo/service-areas/`` (any member; ``?include_inactive=true``);
    ``POST {country_code?, admin1, admin2?}`` (NGO admin)."""

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticated(), IsNgoAdmin()]
        return super().get_permissions()

    def get(self, request):
        queryset = self.scope_to_ngo(NgoServiceArea.objects.select_related("admin1", "admin2"))
        if request.query_params.get("include_inactive") != "true":
            queryset = queryset.filter(is_active=True)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("admin1__name", "admin2__name"), request, view=self)
        return paginator.get_paginated_response(ServiceAreaSerializer(page, many=True).data)

    def post(self, request):
        ngo = self.my_ngo()
        serializer = ServiceAreaCreateSerializer(data=request.data, context={"default_country": ngo.country_code})
        serializer.is_valid(raise_exception=True)
        try:
            area = services.add_service_area(ngo, **serializer.validated_data)
        except services.NgoError as exc:
            return error_response(exc)
        return Response(ServiceAreaSerializer(area).data, status=status.HTTP_201_CREATED)


class ServiceAreaDetailView(NgoPortalView):
    """``GET`` (any member), ``DELETE`` (NGO admin) -- removing an area
    deactivates it (kept as a record of where the NGO used to work)."""

    def get_permissions(self):
        if self.request.method == "DELETE":
            return [IsAuthenticated(), IsNgoAdmin()]
        return super().get_permissions()

    def get_area(self, area_id):
        try:
            return self.scope_to_ngo(NgoServiceArea.objects.select_related("admin1", "admin2")).get(pk=area_id)
        except NgoServiceArea.DoesNotExist, DjangoValidationError, ValueError:
            return None

    def get(self, request, area_id):
        area = self.get_area(area_id)
        if area is None:
            return Response(AREA_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(ServiceAreaSerializer(area).data)

    def delete(self, request, area_id):
        area = self.get_area(area_id)
        if area is None or not area.is_active:
            return Response(AREA_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        services.remove_service_area(area, by=request.user)
        return Response(ServiceAreaSerializer(area).data)
