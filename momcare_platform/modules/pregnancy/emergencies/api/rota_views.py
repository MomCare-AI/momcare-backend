"""The crew rota and training records (Phase 22, design N7).

NGO portal (``IsNgoMember``: the NGO's admin and coordinators). Every view
composes ``NgoScopedQuerysetMixin`` and scopes before any lookup -- another
NGO's shift, record, crew member, ambulance or account is a 404 (or a field
error), never a 403; the request sets only ``app.current_ngo_id``.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import NGO_TENANT_ROLE_CODES, IsNgoMember
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.emergencies import rota
from momcare_platform.modules.pregnancy.emergencies.api.serializers import (
    ReasonSerializer,
    ShiftSerializer,
    ShiftUpdateSerializer,
    TrainingRecordSerializer,
    TrainingRecordUpdateSerializer,
)
from momcare_platform.modules.pregnancy.emergencies.models import Ambulance, CrewMember, CrewShift, TrainingRecord

SHIFT_NOT_FOUND = {"detail": "Shift not found."}
RECORD_NOT_FOUND = {"detail": "Training record not found."}
MAX_EXPIRING_DAYS = 365
MAX_RANGE_DAYS = 62


def error_response(exc: rota.RotaError) -> Response:
    body: dict = {"detail": str(exc), "code": exc.code, **exc.extra}
    if exc.field:
        body[exc.field] = [str(exc)]
    return Response(body, status=exc.status)


def _date(raw: str | None):
    """A ``YYYY-MM-DD`` query value: ``(date or None, refused)``. A date of the
    right shape but impossible (2026-13-01) raises in ``parse_date``."""
    if not raw:
        return None, False
    try:
        value = parse_date(raw)
    except ValueError:
        value = None
    if value is not None and not date(1900, 1, 1) <= value <= date(2100, 12, 31):
        value = None  # 9999-12-31 overflowed the next day's bound: a 500
    return value, value is None


def _get(queryset, pk):
    try:
        return queryset.get(pk=pk)
    except queryset.model.DoesNotExist, DjangoValidationError, ValueError, TypeError:
        return None


class RotaBase(NgoScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsNgoMember]

    def shifts(self):
        return self.scope_to_ngo(CrewShift.objects.all()).select_related("crew_member", "ambulance")

    def records(self):
        return self.scope_to_ngo(TrainingRecord.objects.all()).select_related("crew_member", "user", "verified_by")

    def crew_member(self, pk):
        return _get(self.scope_to_ngo(CrewMember.objects.filter(is_active=True)), pk)

    def ambulance(self, pk):
        return _get(self.scope_to_ngo(Ambulance.objects.filter(is_active=True)), pk)

    def account(self, pk):
        return _get(self.scope_to_ngo(User.objects.filter(is_active=True, role__code__in=NGO_TENANT_ROLE_CODES)), pk)

    def paginate(self, rows, build):
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(rows, self.request, view=self)
        return paginator.get_paginated_response([build(row) for row in page])


# ── Shifts ──────────────────────────────────────────────────────────────────


class CrewShiftListView(RotaBase):
    """``GET /api/ngo/crew-shifts/`` -- ``?from=YYYY-MM-DD&to=`` (default today
    and the next 7 days, at most 62), ``?ambulance=``, ``?crew_member=``,
    ``?status=scheduled|cancelled``. ``POST {crew_member, ambulance?, role?,
    starts_at, ends_at, note?}`` -- 409 ``shift_overlap`` when the person is
    already on a shift then."""

    def get(self, request):
        params = request.query_params
        start, bad_from = _date(params.get("from"))
        end, bad_to = _date(params.get("to"))
        if bad_from or bad_to:
            return Response({"from": ["Use dates like 2026-12-04."]}, status=400)
        start = start or timezone.localdate()
        end = end or start + timedelta(days=7)
        if end < start or (end - start).days > MAX_RANGE_DAYS:
            return Response({"from": [f"Choose a range of at most {MAX_RANGE_DAYS} days."]}, status=400)
        since, _ = rota.day_bounds(start)
        _, until = rota.day_bounds(end)
        queryset = self.shifts().filter(starts_at__lt=until, ends_at__gt=since).order_by("starts_at", "id")
        if params.get("status") in dict(CrewShift.STATUS_CHOICES):
            queryset = queryset.filter(status=params["status"])
        for key, field in (("ambulance", "ambulance_id"), ("crew_member", "crew_member_id")):
            if params.get(key):
                try:
                    queryset = queryset.filter(**{field: params[key]})
                    list(queryset[:1])
                except DjangoValidationError, ValueError:
                    queryset = queryset.none()
        now = timezone.now()
        return self.paginate(queryset, lambda s: rota.shift_payload(s, now=now))

    def post(self, request):
        body = ShiftSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        crew = self.crew_member(data["crew_member"])
        if crew is None:
            return Response({"crew_member": ["Choose an active crew member of your NGO."]}, status=400)
        ambulance = None
        if data.get("ambulance"):
            ambulance = self.ambulance(data["ambulance"])
            if ambulance is None:
                return Response({"ambulance": ["Choose an ambulance of your fleet."]}, status=400)
        try:
            shift = rota.create_shift(
                request.user.ngo_id,
                crew_member=crew,
                ambulance=ambulance,
                starts_at=data["starts_at"],
                ends_at=data["ends_at"],
                role=data.get("role", ""),
                note=data["note"],
                by=request.user,
            )
        except rota.RotaError as exc:
            return error_response(exc)
        return Response(rota.shift_payload(self.shifts().get(pk=shift.pk)), status=status.HTTP_201_CREATED)


class CrewShiftDetailView(RotaBase):
    """``GET``; ``PATCH {ambulance?, role?, starts_at?, ends_at?, note?}`` while
    scheduled and not over (409 ``shift_overlap`` / ``ended`` /
    ``cancelled``)."""

    def get(self, request, shift_id):
        shift = _get(self.shifts(), shift_id)
        if shift is None:
            return Response(SHIFT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(rota.shift_payload(shift))

    def patch(self, request, shift_id):
        shift = _get(self.shifts(), shift_id)
        if shift is None:
            return Response(SHIFT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = ShiftUpdateSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        data = dict(body.validated_data)
        if "ambulance" in data and data["ambulance"] is not None:
            ambulance = self.ambulance(data["ambulance"])
            if ambulance is None:
                return Response({"ambulance": ["Choose an ambulance of your fleet."]}, status=400)
            data["ambulance"] = ambulance
        try:
            rota.update_shift(shift, data)
        except rota.RotaError as exc:
            return error_response(exc)
        return Response(rota.shift_payload(self.shifts().get(pk=shift.pk)))


class CrewShiftCancelView(RotaBase):
    """``POST /api/ngo/crew-shifts/{id}/cancel/ {reason}`` (kept, never
    deleted)."""

    def post(self, request, shift_id):
        shift = _get(self.shifts(), shift_id)
        if shift is None:
            return Response(SHIFT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = ReasonSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            rota.cancel_shift(shift, reason=body.validated_data["reason"])
        except rota.RotaError as exc:
            return error_response(exc)
        return Response(rota.shift_payload(self.shifts().get(pk=shift.pk)))


class RotaView(RotaBase):
    """``GET /api/ngo/rota/?date=YYYY-MM-DD`` (default today) -- the day's
    shifts by ambulance (and "on call"), who is on duty now, and the active
    ambulances nobody covers right now. Derived from the shifts; the
    ambulance's own status is shown as a person set it."""

    def get(self, request):
        day, bad = _date(request.query_params.get("date"))
        day = day or timezone.localdate()
        if bad:
            return Response({"date": ["Use a date like 2026-12-04."]}, status=400)
        start, end = rota.day_bounds(day)
        shifts = list(rota.shifts_overlapping(self.shifts(), start, end).order_by("starts_at", "id"))
        ambulances = list(self.scope_to_ngo(Ambulance.objects.filter(is_active=True)).order_by("registration_number"))
        return Response(rota.rota_payload(shifts, ambulances, day=day))


# ── Training records ────────────────────────────────────────────────────────


class TrainingRecordListView(RotaBase):
    """``GET /api/ngo/training-records/`` -- ``?crew_member=``, ``?user=``,
    ``?status=valid|expiring|expired|no_expiry``, ``?is_active=true|false``
    (default true). ``POST {crew_member | user, course, provider?,
    certificate_number?, completed_on, expires_on?, note?}``."""

    def get(self, request):
        params = request.query_params
        queryset = self.records().order_by("expires_on", "course", "id")
        active = params.get("is_active", "true")
        if active in ("true", "false"):
            queryset = queryset.filter(is_active=active == "true")
        try:
            queryset = queryset.filter(rota.holder_filter(params))
            list(queryset[:1])
        except DjangoValidationError, ValueError:
            queryset = queryset.none()
        today = timezone.localdate()
        wanted = params.get("status")
        horizon = today + timedelta(days=rota.warning_days())
        if wanted == rota.STATUS_EXPIRED:
            queryset = queryset.filter(expires_on__lt=today)
        elif wanted == rota.STATUS_EXPIRING:
            queryset = queryset.filter(expires_on__gte=today, expires_on__lte=horizon)
        elif wanted == rota.STATUS_VALID:
            queryset = queryset.filter(expires_on__gt=horizon)
        elif wanted == rota.STATUS_NO_EXPIRY:
            queryset = queryset.filter(expires_on__isnull=True)
        return self.paginate(queryset, lambda r: rota.record_payload(r, today=today))

    def post(self, request):
        body = TrainingRecordSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        crew = holder = None
        if data.get("crew_member"):
            crew = _get(self.scope_to_ngo(CrewMember.objects.all()), data["crew_member"])
            if crew is None:
                return Response({"crew_member": ["Choose a crew member of your NGO."]}, status=400)
        else:
            holder = self.account(data["user"])
            if holder is None:
                return Response({"user": ["Choose an active account of your NGO."]}, status=400)
        try:
            record = rota.create_record(
                request.user.ngo_id,
                crew_member=crew,
                user=holder,
                course=data["course"],
                provider=data["provider"],
                certificate_number=data["certificate_number"],
                completed_on=data["completed_on"],
                expires_on=data.get("expires_on"),
                note=data["note"],
                by=request.user,
            )
        except rota.RotaError as exc:
            return error_response(exc)
        return Response(rota.record_payload(self.records().get(pk=record.pk)), status=status.HTTP_201_CREATED)


class TrainingExpiringView(RotaBase):
    """``GET /api/ngo/training-records/expiring/?days=`` (default
    ``MOMCARE_TRAINING_EXPIRY_WARNING_DAYS``, 30; at most 365) -- active
    records expiring within that many days or already expired, soonest
    first."""

    def get(self, request):
        raw = request.query_params.get("days")
        try:
            days = int(raw) if raw else rota.warning_days()
        except ValueError:
            days = -1
        if not 0 <= days <= MAX_EXPIRING_DAYS:
            return Response({"days": [f"A number of days from 0 to {MAX_EXPIRING_DAYS}."]}, status=400)
        today = timezone.localdate()
        queryset = rota.expiring(self.records(), today=today, days=days).order_by("expires_on", "course", "id")
        return self.paginate(queryset, lambda r: rota.record_payload(r, today=today))


class TrainingRecordDetailView(RotaBase):
    """``GET``; ``PATCH {course?, provider?, certificate_number?,
    completed_on?, expires_on?, note?}`` (a correction or a renewal; changing
    what was certified clears its verification)."""

    def get(self, request, record_id):
        record = _get(self.records(), record_id)
        if record is None:
            return Response(RECORD_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(rota.record_payload(record))

    def patch(self, request, record_id):
        record = _get(self.records(), record_id)
        if record is None:
            return Response(RECORD_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = TrainingRecordUpdateSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        try:
            rota.update_record(record, body.validated_data)
        except rota.RotaError as exc:
            return error_response(exc)
        return Response(rota.record_payload(self.records().get(pk=record.pk)))


class TrainingRecordActionView(RotaBase):
    """``POST /api/ngo/training-records/{id}/verify/`` (someone other than the
    holder checked the certificate) and ``.../withdraw/ {reason}`` (entered in
    error or no longer held; kept)."""

    record_action = ""

    def post(self, request, record_id):
        record = _get(self.records(), record_id)
        if record is None:
            return Response(RECORD_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            if self.record_action == "verify":
                rota.verify_record(record, by=request.user)
            else:
                body = ReasonSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                rota.withdraw_record(record, by=request.user, reason=body.validated_data["reason"])
        except rota.RotaError as exc:
            return error_response(exc)
        return Response(rota.record_payload(self.records().get(pk=record.pk)))
