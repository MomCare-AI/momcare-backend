"""Family access endpoints (Phase 19, design P4). Feature key ``family_access``
(her hospital's switch; none before enrolment).

Hers (mobile, ``patient``):

- ``GET|POST /api/my-family-access/`` -- her invitations and grants; POST
  invites (records her ``family_access`` consent with the first one);
- ``GET|PATCH /api/my-family-access/{id}/`` -- change the views shared;
- ``POST /api/my-family-access/{id}/revoke/`` -- ends it now (and signs a
  family account out everywhere);
- ``POST /api/my-family-access/{id}/resend/`` -- a fresh link (the old dies).

The family member's (mobile, family mode; a patient account may follow a
relative too):

- ``POST /api/family/invitations/verify/`` and ``.../accept/`` (no sign-in
  needed for a new account; throttled like the other auth routes);
- ``GET /api/family/`` -- the women they follow;
- ``GET /api/family/{grant_id}/summary/`` -- every view she shared;
- ``GET /api/family/{grant_id}/{view}/`` -- one of the five views.

A grant that is not theirs, not active, or whose consent she withdrew is 404,
like an id that does not exist. Nothing here ever returns readings, risk,
labs, documents, notes, care plans, screenings or ids of her record.
"""

from __future__ import annotations

from typing import ClassVar

from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from momcare_platform.core.common.gating import FeatureGatedView, require_feature
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsFamilyViewer, IsPatient
from momcare_platform.core.common.throttling import AUTH_THROTTLES
from momcare_platform.modules.pregnancy.family import payloads, services
from momcare_platform.modules.pregnancy.family.api.serializers import (
    AcceptSerializer,
    InvitationLinkSerializer,
    InviteSerializer,
    UpdateSerializer,
)
from momcare_platform.modules.pregnancy.family.models import SCOPES, FamilyAccessGrant
from momcare_platform.modules.pregnancy.shared import as_uuid

NOT_FOUND = {"detail": "Not found."}


def _error(exc: services.FamilyError) -> Response:
    return Response(exc.body(), status=exc.status)


def her_grant_payload(grant: FamilyAccessGrant) -> dict:
    effective = grant.effective_status
    return {
        "id": str(grant.pk),
        "name": grant.name,
        "relation": grant.relation,
        "email": grant.invite_email,
        "scopes": [s for s in SCOPES if s in (grant.scopes or [])],
        "status": effective,
        "invited_at": grant.invited_at,
        "invite_expires_at": grant.invite_expires_at if grant.status == FamilyAccessGrant.STATUS_PENDING else None,
        "accepted_at": grant.accepted_at,
        "revoked_at": grant.revoked_at,
        "revoke_reason": grant.revoke_reason or None,
        "created_at": grant.created_at,
    }


# ── Hers ──────────────────────────────────────────────────────────────────────


class _HerFamilyView(FeatureGatedView, APIView):
    """Her grants: no RLS on the table (user-keyed); every query filters on her
    own account, so another woman's grant id is a 404."""

    feature_key = services.FEATURE
    permission_classes = [IsAuthenticated, IsPatient]
    # Seeing and ENDING the access she gave stay open while her hospital has
    # the feature off (review batch 44): she could not revoke, and the grant
    # came back to life when the switch was turned on again. Inviting,
    # re-sending and changing a grant stay gated.
    open_while_off = False

    def initial(self, request, *args, **kwargs):
        if self.open_while_off or request.method in ("GET", "HEAD", "OPTIONS"):
            APIView.initial(self, request, *args, **kwargs)
            return
        super().initial(request, *args, **kwargs)

    def mine(self):
        return FamilyAccessGrant.objects.filter(patient_user=self.request.user)

    def get_mine(self, grant_id):
        pk = as_uuid(grant_id)
        return self.mine().filter(pk=pk).first() if pk else None


class FamilyInvitationDailyThrottle(UserRateThrottle):
    """Invitations and re-sends together, per woman per day. The cap on live
    grants did not bound the mail: inviting and revoking in a loop at the
    10-a-minute auth limit sent about 14,000 invitation emails a day to any
    addresses (each also making a family account)."""

    scope = "family_invitation_daily"
    rate = "20/day"


class _SendsInvitationMail(APIView):
    """Each POST emails an address she typed: throttled like the other auth
    mail (``auth_sensitive``), so a loop cannot mail-bomb a stranger from our
    sender or spend the shared quota, and at most 20 a day. Her list (GET) is
    not throttled."""

    def get_throttles(self):
        if self.request.method == "POST":
            self.throttle_scope = "auth_sensitive"
            return [*(throttle() for throttle in AUTH_THROTTLES), FamilyInvitationDailyThrottle()]
        return super().get_throttles()


class MyFamilyAccessListCreateView(_SendsInvitationMail, _HerFamilyView):
    def get(self, request):
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(self.mine().order_by("-created_at", "id"), request, view=self)
        return paginator.get_paginated_response([her_grant_payload(g) for g in page])

    def post(self, request):
        serializer = InviteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            grant, outcome = services.invite(request.user, serializer.validated_data)
        except services.FamilyError as exc:
            return _error(exc)
        body = {**her_grant_payload(grant), "email_sent": bool(outcome), "email_status": str(outcome)}
        return Response(body, status=status.HTTP_201_CREATED)


class MyFamilyAccessDetailView(_HerFamilyView):
    def get(self, request, grant_id):
        grant = self.get_mine(grant_id)
        if grant is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(her_grant_payload(grant))

    def patch(self, request, grant_id):
        grant = self.get_mine(grant_id)
        if grant is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = UpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            grant = services.update(grant, serializer.validated_data)
        except services.FamilyError as exc:
            return _error(exc)
        return Response(her_grant_payload(grant))


class MyFamilyAccessRevokeView(_HerFamilyView):
    open_while_off = True

    def post(self, request, grant_id):
        grant = self.get_mine(grant_id)
        if grant is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        grant = services.revoke(grant, by=request.user)
        return Response(her_grant_payload(grant))


class MyFamilyAccessResendView(_SendsInvitationMail, _HerFamilyView):
    def post(self, request, grant_id):
        grant = self.get_mine(grant_id)
        if grant is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            grant, outcome = services.resend(grant)
        except services.FamilyError as exc:
            return _error(exc)
        return Response({**her_grant_payload(grant), "email_sent": bool(outcome), "email_status": str(outcome)})


# ── The invitation link (no sign-in needed) ───────────────────────────────────


class FamilyInvitationVerifyView(APIView):
    """Read-only: is this link still good, and does the account need a
    password? Like ``verify-reset-token``: the app shows the right form."""

    authentication_classes: ClassVar[list] = []
    permission_classes = [AllowAny]
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        serializer = InvitationLinkSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

        try:
            with bypass_rls():
                grant = services.grant_for_link(
                    serializer.validated_data["invitation"], serializer.validated_data["token"]
                )
                body = services.link_summary(grant)
        except services.FamilyError as exc:
            return _error(exc)
        return Response(body)


class FamilyInvitationAcceptView(APIView):
    """A new account sets its password here (the link proves the address); an
    existing account must be signed in as itself (its token, if any, is read
    by the default authentication)."""

    permission_classes = [AllowAny]
    throttle_classes = AUTH_THROTTLES
    throttle_scope = "auth_sensitive"

    def post(self, request):
        serializer = AcceptSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = request.user if request.user and request.user.is_authenticated else None
        try:
            grant = services.accept(
                data["invitation"], data["token"], new_password=data.get("new_password") or None, request_user=user
            )
        except services.FamilyError as exc:
            return _error(exc)
        return Response(
            {
                "detail": "Invitation accepted. Sign in to follow her pregnancy.",
                "grant_id": str(grant.pk),
                "first_name": grant.patient_user.first_name,
                "scopes": [s for s in SCOPES if s in (grant.scopes or [])],
            }
        )


# ── The family member's views ─────────────────────────────────────────────────


class _FamilyView(APIView):
    permission_classes = [IsAuthenticated, IsFamilyViewer]

    def open_grant(self, grant_id) -> FamilyAccessGrant | None:
        grant = services.viewer_grant(self.request.user, as_uuid(grant_id)) if as_uuid(grant_id) else None
        if grant is not None:
            # Her hospital's switch decides (none before enrolment).
            require_feature(services.FEATURE, grant.patient_user.organization_id)
        return grant


class FamilyListView(_FamilyView):
    def get(self, request):
        rows = [payloads.list_row(g) for g in services.viewer_grants(request.user)]
        return Response({"count": len(rows), "results": rows})


class FamilySummaryView(_FamilyView):
    def get(self, request, grant_id):
        grant = self.open_grant(grant_id)
        if grant is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(payloads.build(grant))


class FamilySectionView(_FamilyView):
    def get(self, request, grant_id, scope):
        grant = self.open_grant(grant_id)
        if grant is None or scope not in SCOPES or scope not in (grant.scopes or []):
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(payloads.build(grant, only=scope))
