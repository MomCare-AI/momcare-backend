"""Emergency transport API (Phase 10B).

- **NGO portal** (``/api/ngo/emergencies/``, ``/api/ngo/ambulances/``,
  ``/api/ngo/crew/``, ``/api/ngo/coordination-notes/``): every view composes
  ``NgoScopedQuerysetMixin``; the request sets only ``app.current_ngo_id``. A
  case is reachable while it is offered to this NGO and still requested, or
  once this NGO owns it -- the same rule as the case's RLS policy. Anything
  else is a 404.
- **Hospital** (``/api/emergencies/``, ``/api/coordination-notes/``):
  ``OrganizationScopedQuerysetMixin`` / ``LocationScopedQuerysetMixin``.
- **Her app** (``/api/my-emergency/``): under ``bypass_rls()`` keyed on her own
  account (she may have no hospital; D18).
"""

from __future__ import annotations

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.countries import is_country_code
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import (
    NGO_TENANT_ROLE_CODES,
    IsHospitalStaff,
    IsNgoMember,
    IsPatient,
    user_role_code,
)
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import (
    LOCATION_SCOPED_ROLE_CODES,
    LocationScopedQuerysetMixin,
    NgoScopedQuerysetMixin,
    OrganizationScopedQuerysetMixin,
    sees_all_locations_in_org,
    user_location_ids,
)
from momcare_platform.core.ngo.api.serializers import resolve_area
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.emergencies import notes as coordination
from momcare_platform.modules.pregnancy.emergencies import rota, services
from momcare_platform.modules.pregnancy.emergencies.api.serializers import (
    AdvanceSerializer,
    AmbulanceSerializer,
    CaseRequestSerializer,
    CrewSerializer,
    DestinationSerializer,
    EtaSerializer,
    NoteCreateSerializer,
    NoteSerializer,
    ReasonSerializer,
    SosSerializer,
    ambulance_payload,
    crew_payload,
    hospital_case_payload,
    my_case_payload,
    ngo_case_payload,
    note_payload,
    prime_page,
)
from momcare_platform.modules.pregnancy.emergencies.models import Ambulance, CrewMember, EmergencyCase

CASE_NOT_FOUND = {"detail": "Emergency case not found."}
AMBULANCE_NOT_FOUND = {"detail": "Ambulance not found."}
CREW_NOT_FOUND = {"detail": "Crew member not found."}


def error_response(exc: services.EmergencyError) -> Response:
    body: dict = {"detail": str(exc), "code": exc.code, **exc.extra}
    if exc.field:
        body[exc.field] = [str(exc)]
    return Response(body, status=exc.status)


def _get(queryset, pk):
    try:
        return queryset.get(pk=pk)
    except queryset.model.DoesNotExist, DjangoValidationError, ValueError:
        return None


def _paginate(view, request, rows, build):
    paginator = DefaultPagination()
    page = paginator.paginate_queryset(rows, request, view=view)
    return paginator.get_paginated_response([build(row) for row in page])


def _paginate_cases(view, request, rows, build, *, ngo_id=None):
    """A page of cases, with each payload's lookups read once for the page."""
    paginator = DefaultPagination()
    page = list(paginator.paginate_queryset(rows, request, view=view))
    prime_page(page, ngo_id=ngo_id)
    return paginator.get_paginated_response([build(row) for row in page])


# ── NGO portal ──────────────────────────────────────────────────────────────


class NgoEmergencyBase(NgoScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsNgoMember]

    def cases(self):
        """Scope first: offered to us and still requested, or ours. The
        application-level twin of the case table's RLS policy."""
        ngo_id = self.request.user.ngo_id
        if ngo_id is None:
            return EmergencyCase.objects.none()
        incoming = Q(
            status=EmergencyCase.STATUS_REQUESTED,
            offers__ngo_id=ngo_id,
            offers__declined_at__isnull=True,
        )
        return (
            EmergencyCase.objects.filter(Q(owner_ngo_id=ngo_id) | incoming)
            .distinct()
            .select_related("admin1", "admin2", "ambulance")
        )

    def get_case(self, case_id):
        return _get(self.cases(), case_id)

    def body(self, case: EmergencyCase, *, events: bool = True) -> dict:
        case = self.cases().get(pk=case.pk) if case.owner_ngo_id == self.request.user.ngo_id else case
        return ngo_case_payload(case, self.request.user.ngo_id, events=events)


class NgoEmergencyListView(NgoEmergencyBase):
    """``GET /api/ngo/emergencies/`` -- ``?view=incoming|mine`` (default both),
    ``?status=`` (comma list), ``?open=true|false``. Newest first."""

    def get(self, request):
        ngo_id = request.user.ngo_id
        queryset = self.cases().order_by("-requested_at", "-id")
        view = request.query_params.get("view")
        if view == "incoming":
            queryset = queryset.filter(status=EmergencyCase.STATUS_REQUESTED).exclude(owner_ngo_id=ngo_id)
        elif view == "mine":
            queryset = queryset.filter(owner_ngo_id=ngo_id)
        wanted = [s for s in (request.query_params.get("status") or "").split(",") if s]
        if wanted:
            queryset = queryset.filter(status__in=wanted)
        if request.query_params.get("open") in ("true", "false"):
            open_ = request.query_params["open"] == "true"
            queryset = (
                queryset.filter(status__in=EmergencyCase.OPEN_STATUSES)
                if open_
                else queryset.exclude(status__in=EmergencyCase.OPEN_STATUSES)
            )
        return _paginate_cases(self, request, queryset, lambda c: ngo_case_payload(c, ngo_id), ngo_id=ngo_id)


class NgoEmergencyDetailView(NgoEmergencyBase):
    def get(self, request, case_id):
        case = self.get_case(case_id)
        if case is None:
            return Response(CASE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(self.body(case))


class NgoEmergencyActionView(NgoEmergencyBase):
    """``POST /api/ngo/emergencies/{id}/<action>/``: accept, decline {reason},
    dispatch {ambulance, eta_minutes?}, en-route {eta_minutes?}, arrive,
    hand-over, close {note}, cancel {reason}, eta {eta_minutes},
    destination {organization}."""

    case_action = ""

    def post(self, request, case_id):
        case = self.get_case(case_id)
        if case is None:
            return Response(CASE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        ngo_id, user, action = request.user.ngo_id, request.user, self.case_action
        try:
            if action == "accept":
                case = services.accept(case, ngo_id=ngo_id, by=user)
            elif action == "decline":
                body = ReasonSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.decline(case, ngo_id=ngo_id, by=user, reason=body.validated_data["reason"])
                return Response({"detail": "Declined. This request no longer shows for your NGO.", "id": str(case.pk)})
            elif action in ("dispatch", "en_route", "arrive", "hand_over"):
                body = AdvanceSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                data = body.validated_data
                case = services.advance(
                    case,
                    action=action,
                    ngo_id=ngo_id,
                    by=user,
                    ambulance_id=data.get("ambulance"),
                    eta_minutes=data.get("eta_minutes"),
                    note=data["note"],
                )
            elif action == "eta":
                body = EtaSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                case = services.update_eta(
                    case, ngo_id=ngo_id, by=user, eta_minutes=body.validated_data["eta_minutes"]
                )
            elif action == "destination":
                body = DestinationSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                case = services.set_destination(
                    case, ngo_id=ngo_id, by=user, organization_id=body.validated_data["organization"]
                )
            elif action == "close":
                body = NoteSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                case = services.close(
                    case, side=EmergencyCase.SIDE_NGO, by=user, ngo_id=ngo_id, note=body.validated_data["note"]
                )
            elif action == "cancel":
                body = ReasonSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                case = services.cancel(
                    case, side=EmergencyCase.SIDE_NGO, by=user, ngo_id=ngo_id, reason=body.validated_data["reason"]
                )
        except services.EmergencyError as exc:
            return error_response(exc)
        return Response(self.body(case))


# ── Ambulances and crews ────────────────────────────────────────────────────

# Phase 22: a crew member may be linked to an account; one query for the lot.
CREW_PREFETCH = Prefetch("crew", queryset=CrewMember.objects.select_related("user"))
CREW_ACCOUNT_TAKEN = {
    "user": ["This account is already linked to another active crew member."],
    "code": "account_already_crew",
}


class NgoFleetBase(NgoScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsNgoMember]

    def ambulances(self):
        return self.scope_to_ngo(Ambulance.objects.all()).select_related("base_admin1", "base_admin2")

    def crew(self):
        return self.scope_to_ngo(CrewMember.objects.all()).select_related("user")

    def crew_account(self, user_id):
        """An active account of this NGO (any of its people: the crew's app
        is the field app) -- anyone else is simply not found."""
        return (
            self.scope_to_ngo(User.objects.filter(is_active=True, role__code__in=NGO_TENANT_ROLE_CODES))
            .filter(pk=user_id)
            .first()
        )

    def body(self, ambulance: Ambulance) -> dict:
        ambulance = self.ambulances().prefetch_related(CREW_PREFETCH).get(pk=ambulance.pk)
        return ambulance_payload(ambulance, busy_ids=services.busy_ambulance_ids(self.request.user.ngo_id))

    def apply(self, ambulance: Ambulance, data: dict, *, partial: bool) -> Response | None:
        """Copy validated fields onto the row; ``None`` when all went well."""
        code = (data.get("country_code") or ambulance.country_code or "PK").upper()
        if not is_country_code(code):
            return Response({"country_code": ["Unknown country code."]}, status=status.HTTP_400_BAD_REQUEST)
        if "base_admin1" in data or not partial:
            if data.get("base_admin1"):
                ambulance.base_admin1, ambulance.base_admin2 = resolve_area(
                    code, data["base_admin1"], data.get("base_admin2")
                )
            else:
                ambulance.base_admin1 = ambulance.base_admin2 = None
        ambulance.country_code = code
        for field in ("registration_number", "vehicle_type", "capacity", "status", "base_address", "remarks"):
            if field in data:
                value = data[field]
                setattr(ambulance, field, value.strip() if isinstance(value, str) else value)
        if "registration_number" in data:
            clash = (
                self.ambulances()
                .filter(registration_number__iexact=ambulance.registration_number, is_active=True)
                .exclude(pk=ambulance.pk)
                .exists()
            )
            if clash:
                return Response(
                    {"registration_number": ["An ambulance with this registration is already in your fleet."]},
                    status=status.HTTP_409_CONFLICT,
                )
        return None


class AmbulanceListView(NgoFleetBase):
    """``GET /api/ngo/ambulances/`` (``?status=available|busy|off``,
    ``?is_active=``); ``POST`` adds a vehicle."""

    def get(self, request):
        busy = services.busy_ambulance_ids(request.user.ngo_id)
        queryset = self.ambulances().prefetch_related(CREW_PREFETCH).order_by("registration_number")
        active = request.query_params.get("is_active", "true")
        if active in ("true", "false"):
            queryset = queryset.filter(is_active=active == "true")
        rows = [ambulance_payload(a, busy_ids=busy) for a in queryset]
        wanted = [s for s in (request.query_params.get("status") or "").split(",") if s]
        if wanted:
            rows = [r for r in rows if r["status"] in wanted]
        return _paginate(self, request, rows, lambda r: r)

    def post(self, request):
        body = AmbulanceSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        ambulance = Ambulance(ngo_id=request.user.ngo_id)
        refused = self.apply(ambulance, body.validated_data, partial=False)
        if refused is not None:
            return refused
        ambulance.save()
        return Response(self.body(ambulance), status=status.HTTP_201_CREATED)


class AmbulanceDetailView(NgoFleetBase):
    def get(self, request, ambulance_id):
        ambulance = _get(self.ambulances(), ambulance_id)
        if ambulance is None:
            return Response(AMBULANCE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(self.body(ambulance))

    def patch(self, request, ambulance_id):
        ambulance = _get(self.ambulances(), ambulance_id)
        if ambulance is None:
            return Response(AMBULANCE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = AmbulanceSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        refused = self.apply(ambulance, body.validated_data, partial=True)
        if refused is not None:
            return refused
        ambulance.save()
        return Response(self.body(ambulance))


class AmbulanceDeactivateView(NgoFleetBase):
    """``POST /api/ngo/ambulances/{id}/deactivate/ {reason}`` -- out of the
    fleet (kept, never deleted). Refused while it is on an open case."""

    def post(self, request, ambulance_id):
        ambulance = _get(self.ambulances(), ambulance_id)
        if ambulance is None:
            return Response(AMBULANCE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        # Locked like a dispatch locks it: a deactivation racing a dispatch
        # left a deactivated ambulance on a live case (its positions refused).
        ambulance = type(ambulance).objects.select_for_update().get(pk=ambulance.pk)
        if ambulance.pk in services.busy_ambulance_ids(request.user.ngo_id):
            return Response(
                {"detail": "This ambulance is on an open case.", "code": "ambulance_busy"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not ambulance.is_active:
            return Response({"detail": "Already deactivated.", "code": "already_deactivated"}, status=400)
        body = ReasonSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        ambulance.deactivate(by=request.user, reason=body.validated_data["reason"])
        return Response(self.body(ambulance))


class CrewListView(NgoFleetBase):
    """``GET /api/ngo/crew/`` (``?ambulance=``, ``?is_active=``); ``POST``."""

    def get(self, request):
        queryset = self.crew().order_by("name")
        active = request.query_params.get("is_active", "true")
        if active in ("true", "false"):
            queryset = queryset.filter(is_active=active == "true")
        if request.query_params.get("ambulance"):
            try:
                queryset = queryset.filter(ambulance_id=request.query_params["ambulance"])
                list(queryset[:1])
            except DjangoValidationError, ValueError:
                queryset = queryset.none()
        return _paginate(self, request, queryset, crew_payload)

    def post(self, request):
        body = CrewSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        ambulance = account = None
        if data.get("ambulance"):
            ambulance = _get(self.ambulances().filter(is_active=True), data["ambulance"])
            if ambulance is None:
                return Response({"ambulance": ["Choose an ambulance of your fleet."]}, status=400)
        if data.get("user"):
            account = self.crew_account(data["user"])
            if account is None:
                return Response({"user": ["Choose an active account of your NGO."]}, status=400)
        try:
            with transaction.atomic():
                member = CrewMember.objects.create(
                    ngo_id=request.user.ngo_id,
                    ambulance=ambulance,
                    name=data["name"].strip(),
                    role=data["role"],
                    phone=data["phone"].strip(),
                    user=account,
                )
        except IntegrityError:
            return Response(CREW_ACCOUNT_TAKEN, status=status.HTTP_409_CONFLICT)
        return Response(crew_payload(member), status=status.HTTP_201_CREATED)


class CrewDetailView(NgoFleetBase):
    """``GET``; ``PATCH {name?, role?, phone?, ambulance?, user?}`` (``user``:
    the account whose app posts this crew member's ambulance positions, or
    null to unlink)."""

    def get(self, request, crew_id):
        member = _get(self.crew(), crew_id)
        if member is None:
            return Response(CREW_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(crew_payload(member))

    def patch(self, request, crew_id):
        member = _get(self.crew(), crew_id)
        if member is None:
            return Response(CREW_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = CrewSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        if "ambulance" in data:
            if data["ambulance"] is None:
                member.ambulance = None
            else:
                ambulance = _get(self.ambulances().filter(is_active=True), data["ambulance"])
                if ambulance is None:
                    return Response({"ambulance": ["Choose an ambulance of your fleet."]}, status=400)
                member.ambulance = ambulance
        linked_before = member.user_id
        if "user" in data:
            if data["user"] is None:
                member.user = None
            else:
                account = self.crew_account(data["user"])
                if account is None:
                    return Response({"user": ["Choose an active account of your NGO."]}, status=400)
                member.user = account
        for field in ("name", "role", "phone"):
            if field in data:
                setattr(member, field, data[field].strip())
        try:
            with transaction.atomic():
                member.save()
                if member.user_id != linked_before:
                    rota.account_link_changed(member)
        except IntegrityError:
            return Response(CREW_ACCOUNT_TAKEN, status=status.HTTP_409_CONFLICT)
        return Response(crew_payload(member))


class CrewDeactivateView(NgoFleetBase):
    def post(self, request, crew_id):
        member = _get(self.crew(), crew_id)
        if member is None:
            return Response(CREW_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if not member.is_active:
            return Response({"detail": "Already deactivated.", "code": "already_deactivated"}, status=400)
        body = ReasonSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        # Locked like a shift booking locks the person, so no shift is booked in between.
        member = type(member).objects.select_for_update(of=("self",)).select_related("user").get(pk=member.pk)
        if not member.is_active:
            return Response({"detail": "Already deactivated.", "code": "already_deactivated"}, status=400)
        member.deactivate(by=request.user, reason=body.validated_data["reason"])
        rota.release_crew(member, reason=body.validated_data["reason"])
        return Response(crew_payload(member))


# ── Hospital side ───────────────────────────────────────────────────────────


class HospitalEmergencyBase(LocationScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsHospitalStaff]
    organization_lookup = "organization"
    location_lookup = "location"

    def cases(self):
        return self.scope_to_organization(EmergencyCase.objects.all()).select_related("admin1", "admin2", "patient")

    def get_case(self, case_id):
        return _get(self.cases(), case_id)

    def patients(self):
        """Her record, scoped to this hospital and (for a clinician) to their
        locations, like every patient lookup (``location__organization``)."""
        user = self.request.user
        if user.organization_id is None:
            return Patient.objects.none()
        queryset = Patient.objects.filter(is_active=True, location__organization_id=user.organization_id)
        if not sees_all_locations_in_org(user):
            if user_role_code(user) not in LOCATION_SCOPED_ROLE_CODES:
                return queryset.none()
            queryset = queryset.filter(location__in=user_location_ids(user))
        return queryset.select_related("location")


class HospitalEmergencyListView(HospitalEmergencyBase):
    """``GET /api/emergencies/`` -- this hospital's cases (``?status=``,
    ``?open=true|false``, ``?patient=``). ``POST`` -- "Request Ambulance for
    Patient" ``{patient, severity, alert?, consent_confirmed?, latitude?,
    longitude?, accuracy_m?, address?, callback_phone?}``."""

    def get(self, request):
        queryset = self.cases().order_by("-requested_at", "-id")
        wanted = [s for s in (request.query_params.get("status") or "").split(",") if s]
        if wanted:
            queryset = queryset.filter(status__in=wanted)
        if request.query_params.get("open") in ("true", "false"):
            open_ = request.query_params["open"] == "true"
            queryset = (
                queryset.filter(status__in=EmergencyCase.OPEN_STATUSES)
                if open_
                else queryset.exclude(status__in=EmergencyCase.OPEN_STATUSES)
            )
        if request.query_params.get("patient"):
            try:
                queryset = queryset.filter(patient_id=request.query_params["patient"])
                list(queryset[:1])
            except DjangoValidationError, ValueError:
                queryset = queryset.none()
        return _paginate_cases(self, request, queryset, hospital_case_payload)

    def post(self, request):
        body = CaseRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        patient = _get(self.patients(), data["patient"])
        if patient is None:
            return Response({"detail": "Patient not found."}, status=status.HTTP_404_NOT_FOUND)
        alert = None
        if data.get("alert"):
            from momcare_platform.modules.pregnancy.alerts.models import Alert  # noqa: PLC0415

            alert = _get(Alert.objects.filter(pregnancy__patient=patient), data["alert"])
            if alert is None:
                return Response({"alert": ["This alert is not one of hers."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            case = services.request_for_patient(
                request.user.organization,
                patient,
                by=request.user,
                severity=data["severity"],
                alert=alert,
                consent_confirmed=data["consent_confirmed"],
                latitude=data.get("latitude"),
                longitude=data.get("longitude"),
                accuracy_m=data.get("accuracy_m"),
                address=data["address"],
                callback_phone=data["callback_phone"],
            )
        except services.EmergencyError as exc:
            return error_response(exc)
        return Response(hospital_case_payload(self.cases().get(pk=case.pk), events=True), status=201)


class HospitalEmergencyDetailView(HospitalEmergencyBase):
    def get(self, request, case_id):
        case = self.get_case(case_id)
        if case is None:
            return Response(CASE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(hospital_case_payload(case, events=True))


class HospitalEmergencyActionView(HospitalEmergencyBase):
    """``POST /api/emergencies/{id}/cancel/ {reason}`` (e.g. transport arranged)
    and ``.../close/ {note}`` (after the handover)."""

    case_action = ""

    def post(self, request, case_id):
        case = self.get_case(case_id)
        if case is None:
            return Response(CASE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            if self.case_action == "cancel":
                body = ReasonSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.cancel(
                    case, side=EmergencyCase.SIDE_HOSPITAL, by=request.user, reason=body.validated_data["reason"]
                )
            else:
                body = NoteSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.close(
                    case, side=EmergencyCase.SIDE_HOSPITAL, by=request.user, note=body.validated_data["note"]
                )
        except services.EmergencyError as exc:
            return error_response(exc)
        return Response(hospital_case_payload(self.get_case(case.pk), events=True))


# ── Her app ─────────────────────────────────────────────────────────────────


class MyEmergencyView(APIView):
    """``GET /api/my-emergency/`` -- her open case, else her latest one, else
    ``{"case": null}``. Under the bypass, keyed on her own account."""

    permission_classes = [IsAuthenticated, IsPatient]

    def get(self, request):
        with bypass_rls():
            mine = EmergencyCase.objects.filter(patient_user=request.user)
            case = (
                mine.filter(status__in=EmergencyCase.OPEN_STATUSES).first() or mine.order_by("-requested_at").first()
            )
            body = {"case": my_case_payload(case) if case is not None else None}
        return Response(body)


class MySosView(APIView):
    """``POST /api/my-emergency/sos/`` -- "Send SOS". Allowed before enrolment
    (D18). ``location_sharing_acknowledged: true`` is required (her consent to
    share her location for this case, D22). 201 with a new case; 200 with the
    open case when she presses again (its location updated)."""

    permission_classes = [IsAuthenticated, IsPatient]

    def post(self, request):
        body = SosSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        admin1 = admin2 = None
        code = (data.get("country_code") or "").upper()
        if data.get("admin1"):
            code = code or "PK"
            if not is_country_code(code):
                return Response({"country_code": ["Unknown country code."]}, status=status.HTTP_400_BAD_REQUEST)
            admin1, admin2 = resolve_area(code, data["admin1"], data.get("admin2"))
        try:
            case, created = services.send_sos(
                request.user,
                acknowledged=data["location_sharing_acknowledged"],
                latitude=data.get("latitude"),
                longitude=data.get("longitude"),
                accuracy_m=data.get("accuracy_m"),
                address=data["address"],
                callback_phone=data["callback_phone"],
                country_code=code,
                admin1=admin1,
                admin2=admin2,
            )
        except services.EmergencyError as exc:
            return error_response(exc)
        with bypass_rls():
            payload = my_case_payload(EmergencyCase.objects.get(pk=case.pk))
        return Response({"case": payload, "created": created}, status=201 if created else 200)


class MySosCancelView(APIView):
    """``POST /api/my-emergency/cancel/ {reason?}`` -- "I am safe now"."""

    permission_classes = [IsAuthenticated, IsPatient]

    def post(self, request):
        body = ReasonSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        with bypass_rls():
            case = EmergencyCase.objects.filter(
                patient_user=request.user, status__in=EmergencyCase.OPEN_STATUSES
            ).first()
            if case is None:
                return Response({"detail": "No emergency in progress.", "code": "no_open_case"}, status=404)
            try:
                case = services.cancel(
                    case, side=EmergencyCase.SIDE_MOTHER, by=request.user, reason=body.validated_data["reason"]
                )
            except services.EmergencyError as exc:
                return error_response(exc)
            payload = my_case_payload(case)
        return Response({"case": payload})


# ── Coordination notes ──────────────────────────────────────────────────────


class NgoCoordinationNoteView(NgoScopedQuerysetMixin, APIView):
    """``GET /api/ngo/coordination-notes/?case=<id>|band_loan=<id>``;
    ``POST {case | band_loan, body}``. Only for a case this NGO owns that has
    a hospital, or a band loan from this NGO to a hospital."""

    permission_classes = [IsAuthenticated, IsNgoMember]

    def _subject(self, params):
        return coordination.ngo_subject(
            self.request.user.ngo_id, case_id=params.get("case"), loan_id=params.get("band_loan")
        )

    def get(self, request):
        try:
            subject = self._subject(request.query_params)
        except coordination.NoteError as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=exc.status)
        rows = self.scope_to_ngo(coordination.notes_for(subject)).order_by("created_at", "id")
        return _paginate(self, request, rows, note_payload)

    def post(self, request):
        body = NoteCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        if body.validated_data.get("band"):
            return Response({"band_loan": ["Name the band loan (band_loan), not the band."]}, status=400)
        try:
            subject = self._subject(body.validated_data)
            note = coordination.add_note(subject, author=request.user, side="ngo", body=body.validated_data["body"])
        except coordination.NoteError as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=exc.status)
        return Response(note_payload(note), status=status.HTTP_201_CREATED)


class HospitalCoordinationNoteView(OrganizationScopedQuerysetMixin, APIView):
    """``GET /api/coordination-notes/?case=<id>|band=<device id>``; ``POST
    {case | band, body}``. A band means its open loan to this hospital."""

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def _subject(self, params):
        return coordination.hospital_subject(
            self.request.user.organization_id, case_id=params.get("case"), band_id=params.get("band")
        )

    def get(self, request):
        try:
            subject = self._subject(request.query_params)
        except coordination.NoteError as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=exc.status)
        rows = self.scope_to_organization(coordination.notes_for(subject)).order_by("created_at", "id")
        return _paginate(self, request, rows, note_payload)

    def post(self, request):
        body = NoteCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        if body.validated_data.get("band_loan"):
            return Response({"band": ["Name the band (band), as your device list shows it."]}, status=400)
        try:
            subject = self._subject(body.validated_data)
            note = coordination.add_note(
                subject, author=request.user, side="hospital", body=body.validated_data["body"]
            )
        except coordination.NoteError as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=exc.status)
        return Response(note_payload(note), status=status.HTTP_201_CREATED)
