"""Live ambulance tracking and the NGO-raised case (Phase 22, design N4).

- **Crew app** (``/api/ngo/field/ambulance/...``, ``IsNgoFieldStaff``): the
  field-worker account linked to a crew member sees its ambulance and the case
  it is on (her location and callback only through the NGO's live grant, as in
  the portal) and posts the ambulance's fixes. Under ``/api/ngo/field/`` so the
  Phase 21 rule holds: a field worker reaches nothing else of the NGO's.
- **NGO portal** (``IsNgoMember``): a coordinator relays fixes for an
  ambulance (``/api/ngo/ambulances/{id}/positions/``), reads the owned case's
  track (``/api/ngo/emergencies/{id}/track/``), and opens a case from an
  emergency referral (``/api/ngo/referrals/{id}/emergency/``).

Every view composes ``NgoScopedQuerysetMixin``: scoped to the caller's NGO
before any lookup, so another NGO's ambulance, case or referral is a 404.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common import sync
from momcare_platform.core.common.permissions import IsNgoFieldStaff, IsNgoMember
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin
from momcare_platform.modules.pregnancy.emergencies import routing, services, tracking
from momcare_platform.modules.pregnancy.emergencies.api.serializers import (
    PositionSerializer,
    ReferralEmergencySerializer,
    ambulance_brief,
    ngo_case_payload,
)
from momcare_platform.modules.pregnancy.emergencies.api.views import error_response
from momcare_platform.modules.pregnancy.emergencies.models import Ambulance, AmbulancePosition, EmergencyCase

CASE_NOT_FOUND = {"detail": "Emergency case not found."}
AMBULANCE_NOT_FOUND = {"detail": "Ambulance not found."}


class PositionBatchSerializer(serializers.Serializer):
    """Schema only: ``{items: [fix, ...]}`` (≤ 100, ≤ 1 MB, gzip accepted)."""

    items = PositionSerializer(many=True)


def _get(queryset, pk):
    try:
        return queryset.get(pk=pk)
    except queryset.model.DoesNotExist, DjangoValidationError, ValueError, TypeError:
        return None


def post_fixes(request, ambulance: Ambulance, *, source: str) -> Response:
    """The shared body of both position endpoints: the batch is read (X7),
    the live case found by the server, each fix stored in its own savepoint
    (``created | duplicate | rejected``), then the case's ETA refreshed."""
    items, error = sync.read_batch(request)
    if error is not None:
        return error
    try:
        case = tracking.live_case_for(ambulance)
    except services.EmergencyError as exc:
        return error_response(exc)

    def handle(item: dict) -> sync.ItemResult:
        body = PositionSerializer(data=item)
        body.is_valid(raise_exception=True)
        return tracking.record_fix(case, ambulance, body.validated_data, by=request.user, source=source)

    results = sync.apply_batch(items, handle)
    if any(r.status == sync.CREATED for r in results):
        tracking.refresh_case_eta(case)
    case.refresh_from_db()
    contact = case.contact if hasattr(case, "contact") else None
    return Response(
        {
            **sync.results_payload(results),
            "case": {"id": str(case.pk), "status": case.status},
            "eta": tracking.eta_for(case, position=tracking.latest_position(case), pickup=contact),
            "server_time": timezone.now(),
        }
    )


# ── The crew's app ──────────────────────────────────────────────────────────


class FieldAmbulanceView(NgoScopedQuerysetMixin, APIView):
    """``GET /api/ngo/field/ambulance/`` -- for the account linked to a crew
    member: its ambulance and the case it is on now (status, where to go -- her
    location and callback through the NGO's live grant --, the destination and
    the ETA), else ``case: null``. ``crew: null`` for an account that is not
    crew. How often to post fixes is the app's choice; ``routing`` says which
    ETA provider answers."""

    permission_classes = [IsAuthenticated, IsNgoFieldStaff]

    def get(self, request):
        crew = tracking.crew_record(request.user)
        ambulance = crew.ambulance if crew is not None else None
        if ambulance is not None and not ambulance.is_active:
            ambulance = None
        case = tracking.committed_case(ambulance) if ambulance is not None else None
        return Response(
            {
                "crew": ({"id": str(crew.pk), "name": crew.name, "role": crew.role} if crew is not None else None),
                "ambulance": ambulance_brief(ambulance),
                "case": ngo_case_payload(case, request.user.ngo_id) if case is not None else None,
                "routing": {"provider": routing.configured_provider()},
                "max_items_per_batch": sync.MAX_ITEMS,
                "server_time": timezone.now(),
            }
        )


class FieldAmbulancePositionsView(NgoScopedQuerysetMixin, APIView):
    """``POST /api/ngo/field/ambulance/positions/`` ``{items: [{client_id,
    latitude, longitude, accuracy_m?, speed_kmh?, heading_deg?,
    recorded_at}]}`` -- the crew's fixes for its own ambulance. 409
    ``not_crew`` for an account that is no active crew member on an
    ambulance; 409 ``no_live_case`` when the ambulance is not dispatched, en
    route or arrived on a case; 409 ``access_ended`` once the NGO's access to
    the case ended. Per fix: ``created | duplicate | rejected``."""

    permission_classes = [IsAuthenticated, IsNgoFieldStaff]

    @extend_schema(request=PositionBatchSerializer)
    def post(self, request):
        crew = tracking.crew_record(request.user)
        ambulance = crew.ambulance if crew is not None else None
        if ambulance is None or not ambulance.is_active:
            return Response(
                {
                    "detail": "Your account is not crew on an ambulance of your NGO. Ask a coordinator.",
                    "code": "not_crew",
                },
                status=status.HTTP_409_CONFLICT,
            )
        return post_fixes(request, ambulance, source=AmbulancePosition.SOURCE_CREW_APP)


# ── The NGO portal ──────────────────────────────────────────────────────────


class AmbulancePositionsView(NgoScopedQuerysetMixin, APIView):
    """``POST /api/ngo/ambulances/{id}/positions/`` -- a coordinator relays
    fixes for one of the NGO's ambulances (phoned in by the crew, or from a
    vehicle tracker): the same batch, the same rules as the crew's app."""

    permission_classes = [IsAuthenticated, IsNgoMember]

    @extend_schema(request=PositionBatchSerializer)
    def post(self, request, ambulance_id):
        ambulance = _get(self.scope_to_ngo(Ambulance.objects.filter(is_active=True)), ambulance_id)
        if ambulance is None:
            return Response(AMBULANCE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return post_fixes(request, ambulance, source=AmbulancePosition.SOURCE_PORTAL)


class NgoEmergencyTrackView(NgoScopedQuerysetMixin, APIView):
    """``GET /api/ngo/emergencies/{id}/track/`` -- the owning NGO's live view
    of its ambulance on the case: the newest 500 fixes (oldest first), the
    latest one and the ETA. Readable only while its access grant is live (the
    same moment her location is): afterwards ``access.active`` is false and no
    fix is returned (the database refuses them too)."""

    permission_classes = [IsAuthenticated, IsNgoMember]

    def get(self, request, case_id):
        ngo_id = request.user.ngo_id
        case = _get(EmergencyCase.objects.filter(owner_ngo_id=ngo_id).select_related("ambulance", "contact"), case_id)
        if case is None:
            return Response(CASE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        grant = services.active_grant(case, ngo_id)
        fixes = tracking.track(case) if grant is not None else []
        latest = fixes[-1] if fixes else None
        contact = case.contact if grant is not None and hasattr(case, "contact") else None
        return Response(
            {
                "case": {"id": str(case.pk), "status": case.status, "status_label": case.get_status_display()},
                "ambulance": ambulance_brief(case.ambulance),
                "access": {"active": grant is not None, "expires_at": grant.expires_at if grant else None},
                "positions": [tracking.fix_payload(p) for p in fixes],
                "latest": tracking.fix_payload(latest) if latest is not None else None,
                "eta": tracking.eta_for(case, position=latest, pickup=contact) if grant is not None else None,
                "limit": tracking.MAX_TRACK_POINTS,
            }
        )


class NgoReferralEmergencyView(NgoScopedQuerysetMixin, APIView):
    """``POST /api/ngo/referrals/{id}/emergency/ {severity?, latitude?,
    longitude?, accuracy_m?, address?, callback_phone?}`` -- open an
    emergency case from one of the NGO's own open **emergency** referrals,
    owned by the NGO at once (source ``ngo_field``; nothing is routed to
    another NGO). Her location: the point given, else her registered home
    with her ``home_location`` consent. 409 ``not_emergency_referral``,
    ``referral_not_open``, ``consent_withdrawn``, ``case_already_open``."""

    permission_classes = [IsAuthenticated, IsNgoMember]

    def post(self, request, referral_id):
        from momcare_platform.modules.pregnancy.community.models import CommunityReferral  # noqa: PLC0415

        referral = _get(
            self.scope_to_ngo(CommunityReferral.objects.select_related("member", "member__admin1", "member__admin2")),
            referral_id,
        )
        if referral is None:
            return Response({"detail": "Referral not found."}, status=status.HTTP_404_NOT_FOUND)
        body = ReferralEmergencySerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        try:
            case = services.open_from_referral(
                referral,
                ngo_id=request.user.ngo_id,
                by=request.user,
                severity=data["severity"],
                latitude=data.get("latitude"),
                longitude=data.get("longitude"),
                accuracy_m=data.get("accuracy_m"),
                address=data["address"],
                callback_phone=data["callback_phone"],
            )
        except services.EmergencyError as exc:
            return error_response(exc)
        case = EmergencyCase.objects.select_related("admin1", "admin2", "ambulance").get(pk=case.pk)
        return Response(ngo_case_payload(case, request.user.ngo_id, events=True), status=status.HTTP_201_CREATED)
