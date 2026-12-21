"""Availability and appointment endpoints (Phase 8, MC-029...031, MC-045).

Web (hospital staff, every lookup scoped to the caller's hospital first, so
another hospital's slot or appointment is a 404):

- ``GET|POST /api/availability-slots/`` (``?from=&to=`` dates, ``?staff=``,
  ``?location=``, ``?type=``, ``?available=true``).
- ``POST /api/availability-slots/bulk/`` -- a weekly pattern of slots at once
  (``preview: true`` counts them, saves nothing).
- ``GET|PATCH|DELETE /api/availability-slots/{id}/`` (DELETE withdraws).
- ``GET|POST /api/appointments/`` -- the calendar (``?from=&to=&staff=&location=
  &status=&patient=&type=``, ``?assigned_to=me``); POST books for a patient.
- ``GET /api/appointments/today/`` -- today's list in the hospital's zone.
- ``GET|PATCH /api/appointments/{id}/`` (staff notes; ``status: completed``).
- ``POST /api/appointments/{id}/cancel/``, ``/reschedule/``, ``/no-show/``.

Slots: a hospital admin manages anyone's; a clinician manages only their own.

Mobile (hers; enrolled pregnancy required to book, D18):
``GET /api/my-appointments/available-slots/``, ``GET|POST /api/my-appointments/``,
``GET /api/my-appointments/{id}/``, ``POST .../{id}/reschedule/``, ``POST .../{id}/cancel/``.

Phase 19 (design C10, feature ``teleconsult``): a slot may be ``mode: video``;
booking one needs her ``video_terms_acknowledged: true`` (per booking). The
link is served only by ``GET /api/appointments/{id}/join/`` (the appointment's
own clinician) and ``GET /api/my-appointments/{id}/join/`` (her), from 15
minutes before the start to 30 minutes after the end; never in a list, an email
or a notification. No chat and no recording: messaging stays one-way.
"""

from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from momcare_platform.core.common.gating import FeatureGatedView, feature_enabled
from momcare_platform.core.common.net import client_ip
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsHospitalStaff, user_role_code
from momcare_platform.core.common.scoping import scope_to_assigned_staff
from momcare_platform.core.common.timezones import day_bounds_utc_for_tz, resolve_location_tz
from momcare_platform.core.locations.models import Location
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.core.staff.models import Staff
from momcare_platform.modules.pregnancy.appointments import services
from momcare_platform.modules.pregnancy.appointments.api.serializers import (
    AppointmentSerializer,
    AppointmentUpdateSerializer,
    BookSerializer,
    CancelSerializer,
    MyAppointmentSerializer,
    MySlotSerializer,
    RescheduleSerializer,
    SlotSerializer,
    SlotWriteSerializer,
    StaffBookSerializer,
    WeeklySlotsSerializer,
)
from momcare_platform.modules.pregnancy.appointments.models import (
    MODE_CHOICES,
    MODE_VIDEO,
    TYPE_CHOICES,
    Appointment,
    AvailabilitySlot,
)
from momcare_platform.modules.pregnancy.shared import (
    ENROLMENT_REQUIRED,
    PATIENT_NOT_FOUND,
    HerView,
    StaffScopedView,
    as_uuid,
    parse_day,
)

SLOT_NOT_FOUND = {"detail": "Slot not found."}
APPOINTMENT_NOT_FOUND = {"detail": "Appointment not found."}
DEFAULT_RANGE_DAYS = 7
MAX_RANGE_DAYS = 62


def _conflict(exc) -> Response:
    return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)


def _terms_required(exc) -> Response:
    return Response(
        {"video_terms_acknowledged": [str(exc)], "code": "video_terms_required"}, status=status.HTTP_400_BAD_REQUEST
    )


def _join_response(request, appointment, side: str) -> Response:
    """The link (or the phone-call instruction), audited: who fetched which
    appointment's link, when -- never the link itself in the log."""
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.core.organization.models import AuditLog  # noqa: PLC0415

    try:
        info = services.join(appointment, side=side)
    except services.JoinRefused as exc:
        return Response(exc.body(), status=status.HTTP_409_CONFLICT)
    # Written under the bypass like the media-link audit: it records, reads nothing.
    with bypass_rls():
        AuditLog.objects.create(
            user=request.user,
            action=AuditLog.ACTION_READ,
            resource="appointment-video-link",
            resource_id=str(appointment.pk),
            ip_address=client_ip(request),
            endpoint=request.path[:255],
        )
    opens, closes = services.join_window(appointment)
    return Response(
        {
            "appointment_id": str(appointment.pk),
            "provider": info.provider,
            "join_url": info.join_url,
            "instructions": info.instructions,
            "limits": info.limits,
            "demo_service": info.demo_service,
            "opens_at": opens,
            "closes_at": closes,
            "recording": False,
        }
    )


def _hospital_tz(user):
    """The hospital's own zone (``Organization.timezone``), else UTC."""
    organization = getattr(user, "organization", None)
    return ZoneInfo(str(organization.timezone)) if organization and organization.timezone else ZoneInfo("UTC")


def _window(request, tz, *, default_days: int = DEFAULT_RANGE_DAYS):
    """``?from=&to=`` calendar dates in ``tz`` -> UTC bounds [start, end)."""
    start, error = parse_day(request.query_params.get("from"), field="from")
    if error:
        return None, None, error
    end, error = parse_day(request.query_params.get("to"), field="to")
    if error:
        return None, None, error
    for day, field in ((start, "from"), (end, "to")):
        if day is not None and not 1900 <= day.year <= 2100:
            # 9999-12-31 overflowed when the day's end was computed (500).
            return None, None, Response({field: ["Use a date between 1900 and 2100."]}, status=400)
    today = timezone.localtime(timezone.now(), tz).date()
    start = start or today
    end = end or start + timedelta(days=default_days - 1)
    if end < start:
        return None, None, Response({"to": ["Must be on or after 'from'."]}, status=status.HTTP_400_BAD_REQUEST)
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        return None, None, Response({"to": [f"At most {MAX_RANGE_DAYS} days at once."]}, status=400)
    return day_bounds_utc_for_tz(tz, start)[0], day_bounds_utc_for_tz(tz, end)[1], None


def _filter_uuid(queryset, request, param: str, lookup: str):
    value = request.query_params.get(param)
    if not value:
        return queryset
    pk = as_uuid(value)
    return queryset.filter(**{lookup: pk}) if pk else queryset.none()


# ── Staff: slots ──────────────────────────────────────────────────────────────


class SlotStaffView(FeatureGatedView, StaffScopedView):
    feature_key = "appointments"  # Phase 16 switch

    def slots(self):
        return (
            self.scope_to_organization(AvailabilitySlot.objects.all())
            .select_related("location", "staff__user")
            .annotate(
                _is_booked=Exists(Appointment.objects.filter(slot=OuterRef("pk"), status__in=Appointment.HOLDS_SLOT))
            )
        )

    def get_slot(self, slot_id):
        pk = as_uuid(slot_id)
        return self.slots().filter(pk=pk).first() if pk else None

    def is_admin(self) -> bool:
        return user_role_code(self.request.user) == settings.ROLE_HOSPITAL_ADMIN

    def may_manage(self, slot) -> bool:
        """A hospital admin manages every slot; a clinician only their own."""
        return self.is_admin() or slot.staff.user_id == self.request.user.pk

    def org_staff(self, staff_id):
        pk = as_uuid(staff_id)
        if pk is None:
            return None
        return Staff.objects.filter(
            pk=pk, is_active=True, user__is_active=True, user__organization_id=self.request.user.organization_id
        ).first()

    def slot_staff(self, request, staff_id):
        """The staff member a new slot is for, or a refusal: named staff must be
        an active member of this hospital; none named = the caller; a clinician
        adds availability only for themselves (an admin for anyone)."""
        if staff_id:
            staff = self.org_staff(staff_id)
            if staff is None:
                return None, Response({"staff": ["Not an active staff member of this hospital."]}, status=400)
        else:
            staff = getattr(request.user, "staff", None)
            if staff is None:
                return None, Response({"staff": ["Choose the staff member this slot is for."]}, status=400)
        if not self.is_admin() and staff.user_id != request.user.pk:
            return None, Response(
                {"detail": "You can add availability only for yourself."}, status=status.HTTP_403_FORBIDDEN
            )
        return staff, None

    def org_location(self, location_id):
        pk = as_uuid(location_id)
        if pk is None:
            return None
        return Location.objects.filter(
            pk=pk, organization_id=self.request.user.organization_id, is_active=True
        ).first()


class AvailabilitySlotListCreateView(SlotStaffView):
    def get(self, request):
        start, end, error = _window(request, _hospital_tz(request.user))
        if error:
            return error
        queryset = self.slots().filter(starts_at__gte=start, starts_at__lt=end, is_active=True)
        queryset = _filter_uuid(queryset, request, "staff", "staff_id")
        queryset = _filter_uuid(queryset, request, "location", "location_id")
        if request.query_params.get("type"):
            queryset = queryset.filter(appointment_type=request.query_params["type"])
        if request.query_params.get("available") in ("true", "1"):
            queryset = services.bookable_slots(queryset)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("starts_at", "id"), request, view=self)
        return paginator.get_paginated_response(SlotSerializer(page, many=True).data)

    def post(self, request):
        serializer = SlotWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        missing = [f for f in ("location", "starts_at", "ends_at") if not data.get(f)]
        if missing:
            return Response({f: ["This field is required."] for f in missing}, status=status.HTTP_400_BAD_REQUEST)
        staff, refused = self.slot_staff(request, data.get("staff"))
        if refused is not None:
            return refused
        location = self.org_location(data["location"])
        if location is None:
            return Response({"location": ["Not an active location of this hospital."]}, status=400)
        problem = services.slot_time_problem(data["starts_at"], data["ends_at"])
        if problem is not None:
            return Response({problem[0]: [problem[1]]}, status=400)
        try:
            slot = services.create_slot(
                location=location,
                staff=staff,
                starts_at=data["starts_at"],
                ends_at=data["ends_at"],
                appointment_type=data.get("appointment_type") or "",
                notes=data.get("notes") or "",
                by=request.user,
                mode=data.get("mode") or "in_person",
            )
        except services.AppointmentError as exc:
            return _conflict(exc)
        return Response(SlotSerializer(self.get_slot(slot.pk)).data, status=status.HTTP_201_CREATED)


class AvailabilitySlotBulkCreateView(SlotStaffView):
    """``POST /api/availability-slots/bulk/``: a weekly pattern of slots for one
    staff member at one location, e.g. Mon-Fri 09:00-13:00 in 20-minute slots
    for the next four weeks. Same permission, scoping and rules as the single
    create; times are wall-clock in the location's zone. A slot already in the
    past or overlapping an active slot of the same staff member is skipped and
    counted. ``preview: true`` saves nothing (200)."""

    @extend_schema(request=WeeklySlotsSerializer)
    def post(self, request):
        serializer = WeeklySlotsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        staff, refused = self.slot_staff(request, data.get("staff"))
        if refused is not None:
            return refused
        location = self.org_location(data["location"])
        if location is None:
            return Response({"location": ["Not an active location of this hospital."]}, status=400)
        tz = resolve_location_tz(location)
        if data["from_date"] < timezone.localtime(timezone.now(), tz).date():
            return Response({"from_date": ["Must be today or later (the location's date)."]}, status=400)
        times = services.weekly_slot_times(
            tz=tz,
            days_of_week=data["days_of_week"],
            start_time=data["start_time"],
            end_time=data["end_time"],
            slot_minutes=data["slot_minutes"],
            from_date=data["from_date"],
            to_date=data["to_date"],
        )
        if len(times) > services.MAX_WEEKLY_SLOTS:
            return Response(
                {
                    "detail": f"At most {services.MAX_WEEKLY_SLOTS} slots at once; this asks for {len(times)}.",
                    "code": "too_many_slots",
                    "total_requested": len(times),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        preview = data["preview"]
        try:
            result = services.create_weekly_slots(
                location=location,
                staff=staff,
                times=times,
                appointment_type=data.get("appointment_type") or "",
                notes=data.get("notes") or "",
                by=request.user,
                mode=data.get("mode") or "in_person",
                preview=preview,
            )
        except services.SlotRuleError as exc:
            # The single create's rule, said in this request's own fields.
            field = {"starts_at": "to_date", "ends_at": "slot_minutes"}.get(exc.field, exc.field)
            return Response({field: [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result, status=status.HTTP_200_OK if preview else status.HTTP_201_CREATED)


class AvailabilitySlotDetailView(SlotStaffView):
    def get(self, request, slot_id):
        slot = self.get_slot(slot_id)
        if slot is None:
            return Response(SLOT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(SlotSerializer(slot).data)

    def patch(self, request, slot_id):
        slot = self.get_slot(slot_id)
        if slot is None:
            return Response(SLOT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if not self.may_manage(slot):
            return Response({"detail": "You can change only your own availability."}, status=403)
        serializer = SlotWriteSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        changes: dict = {}
        for field in ("starts_at", "ends_at", "notes", "mode"):
            if field in data:
                changes[field] = data[field]
        if "appointment_type" in data:
            changes["appointment_type"] = data["appointment_type"] or ""
        if "location" in data:
            location = self.org_location(data["location"])
            if location is None:
                return Response({"location": ["Not an active location of this hospital."]}, status=400)
            changes["location"] = location
        if "staff" in data:
            staff = self.org_staff(data["staff"])
            if staff is None or (not self.is_admin() and staff.user_id != request.user.pk):
                return Response({"staff": ["Not a staff member you can assign."]}, status=400)
            changes["staff"] = staff
        if "starts_at" in changes and changes["starts_at"] <= timezone.now():
            return Response({"starts_at": ["Must be in the future."]}, status=400)
        if "starts_at" in changes and changes["starts_at"] > timezone.now() + services.MAX_SLOT_AHEAD:
            return Response({"starts_at": [services.MAX_SLOT_AHEAD_MESSAGE]}, status=400)
        try:
            services.update_slot(slot, changes=changes)
        except services.AppointmentError as exc:
            return _conflict(exc)
        return Response(SlotSerializer(self.get_slot(slot.pk)).data)

    def delete(self, request, slot_id):
        slot = self.get_slot(slot_id)
        if slot is None:
            return Response(SLOT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if not self.may_manage(slot):
            return Response({"detail": "You can change only your own availability."}, status=403)
        try:
            services.withdraw_slot(slot, by=request.user)
        except services.AppointmentError as exc:
            return _conflict(exc)
        return Response(status=status.HTTP_204_NO_CONTENT)


# ── Staff: appointments ───────────────────────────────────────────────────────


class AppointmentStaffView(FeatureGatedView, StaffScopedView):
    feature_key = "appointments"

    def appointments(self):
        # Her row is prefetched, never joined: appointments stay with the sender
        # after a transfer while her patient row moves, and an INNER JOIN under
        # RLS dropped the sender's own bookings from its calendar.
        return (
            self.scope_to_organization(Appointment.objects.all())
            .select_related("location", "staff__user")
            .prefetch_related("patient")
        )

    def get_appointment(self, appointment_id):
        pk = as_uuid(appointment_id)
        return self.appointments().filter(pk=pk).first() if pk else None

    def filtered(self, request, queryset):
        queryset = _filter_uuid(queryset, request, "staff", "staff_id")
        queryset = _filter_uuid(queryset, request, "location", "location_id")
        queryset = _filter_uuid(queryset, request, "patient", "patient_id")
        if request.query_params.get("status"):
            queryset = queryset.filter(status=request.query_params["status"])
        if request.query_params.get("type"):
            queryset = queryset.filter(appointment_type=request.query_params["type"])
        return scope_to_assigned_staff(queryset, request, path_prefix="pregnancy__")

    def page(self, request, queryset):
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("starts_at", "id"), request, view=self)
        return paginator.get_paginated_response(AppointmentSerializer(page, many=True).data)


class AppointmentListCreateView(AppointmentStaffView):
    def get(self, request):
        start, end, error = _window(request, _hospital_tz(request.user))
        if error:
            return error
        queryset = self.appointments().filter(starts_at__gte=start, starts_at__lt=end)
        return self.page(request, self.filtered(request, queryset))

    def post(self, request):
        serializer = StaffBookSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        patient = self.scoped_patient(data["patient"])
        if patient is None or not patient.is_active:
            return Response(PATIENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        pregnancy = patient.pregnancies.filter(status=Pregnancy.STATUS_ACTIVE).first()
        try:
            appointment = services.book(
                slot_id=data["slot"],
                patient=patient,
                pregnancy=pregnancy,
                appointment_type=data.get("appointment_type"),
                reason=data.get("reason") or "",
                by=request.user,
                video_terms=serializer.video_terms(),
            )
        except LookupError:
            return Response(SLOT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        except services.VideoTermsRequired as exc:
            return _terms_required(exc)
        except services.AppointmentError as exc:
            return _conflict(exc)
        return Response(AppointmentSerializer(self.get_appointment(appointment.pk)).data, status=201)


class AppointmentTodayView(AppointmentStaffView):
    def get(self, request):
        tz = _hospital_tz(request.user)
        location = None
        if request.query_params.get("location"):
            pk = as_uuid(request.query_params["location"])
            location = (
                Location.objects.filter(pk=pk, organization_id=request.user.organization_id).first() if pk else None
            )
            if location is not None:
                tz = resolve_location_tz(location)
        today: date = timezone.localtime(timezone.now(), tz).date()
        start, end = day_bounds_utc_for_tz(tz, today)
        queryset = self.appointments().filter(starts_at__gte=start, starts_at__lt=end)
        return self.page(request, self.filtered(request, queryset))


class AppointmentDetailView(AppointmentStaffView):
    def get(self, request, appointment_id):
        appointment = self.get_appointment(appointment_id)
        if appointment is None:
            return Response(APPOINTMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(AppointmentSerializer(appointment).data)

    def patch(self, request, appointment_id):
        appointment = self.get_appointment(appointment_id)
        if appointment is None:
            return Response(APPOINTMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = AppointmentUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if "staff_notes" in data:
            appointment.staff_notes = data["staff_notes"]
            appointment.save(update_fields=["staff_notes", "updated_at"])
        if data.get("status") == Appointment.STATUS_COMPLETED:
            try:
                services.complete(appointment, by=request.user)
            except services.AppointmentError as exc:
                # The notes above were written in this request: a refused
                # completion keeps none of it.
                transaction.set_rollback(True)
                return _conflict(exc)
        return Response(AppointmentSerializer(self.get_appointment(appointment.pk)).data)


class AppointmentCancelView(AppointmentStaffView):
    def post(self, request, appointment_id):
        appointment = self.get_appointment(appointment_id)
        if appointment is None:
            return Response(APPOINTMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = CancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            services.cancel(appointment, by=request.user, reason=serializer.validated_data.get("reason") or "")
        except services.AppointmentError as exc:
            return _conflict(exc)
        return Response(AppointmentSerializer(self.get_appointment(appointment.pk)).data)


class AppointmentRescheduleView(AppointmentStaffView):
    def post(self, request, appointment_id):
        appointment = self.get_appointment(appointment_id)
        if appointment is None:
            return Response(APPOINTMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = RescheduleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            new = services.reschedule(
                appointment,
                slot_id=serializer.validated_data["slot"],
                by=request.user,
                reason=serializer.validated_data.get("reason"),
                video_terms=serializer.video_terms(),
            )
        except LookupError:
            return Response(SLOT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        except services.VideoTermsRequired as exc:
            return _terms_required(exc)
        except services.AppointmentError as exc:
            return _conflict(exc)
        return Response(AppointmentSerializer(self.get_appointment(new.pk)).data, status=201)


class AppointmentJoinView(AppointmentStaffView):
    """The appointment's own clinician only (another staff member of the
    hospital sees it in the calendar, but the call is not theirs: 403)."""

    feature_key = "teleconsult"  # depends on appointments: both must be on

    def get(self, request, appointment_id):
        appointment = self.get_appointment(appointment_id)
        if appointment is None:
            return Response(APPOINTMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if appointment.staff.user_id != request.user.pk:
            return Response(
                {"detail": "Only the clinician of this appointment can join its video call.", "code": "not_your_call"},
                status=status.HTTP_403_FORBIDDEN,
            )
        return _join_response(request, appointment, "staff")


class AppointmentNoShowView(AppointmentStaffView):
    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def post(self, request, appointment_id):
        appointment = self.get_appointment(appointment_id)
        if appointment is None:
            return Response(APPOINTMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            services.mark_no_show(appointment, by=request.user)
        except services.AppointmentError as exc:
            return _conflict(exc)
        return Response(AppointmentSerializer(self.get_appointment(appointment.pk)).data)


# ── Hers ──────────────────────────────────────────────────────────────────────


class MyAppointmentsView(FeatureGatedView, HerView):
    feature_key = "appointments"

    def mine(self):
        return self.her_rows(Appointment.objects.all()).select_related("location", "staff__user")

    def get_mine(self, appointment_id):
        pk = as_uuid(appointment_id)
        return self.mine().filter(pk=pk).first() if pk else None


class MyAvailableSlotsView(MyAppointmentsView):
    def get(self, request):
        org_id = request.user.organization_id
        if org_id is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        pregnancy = self.her_pregnancy()
        tz = resolve_location_tz(pregnancy.patient.location) if pregnancy else _hospital_tz(request.user)
        start, end, error = _window(request, tz, default_days=14)
        if error:
            return error
        queryset = services.bookable_slots(
            AvailabilitySlot.objects.filter(organization_id=org_id, starts_at__gte=start, starts_at__lt=end)
        ).select_related("location", "staff__user")
        queryset = _filter_uuid(queryset, request, "location", "location_id")
        queryset = _filter_uuid(queryset, request, "staff", "staff_id")
        requested = request.query_params.get("type")
        if requested:
            if requested not in dict(TYPE_CHOICES):
                return Response({"type": ["Unknown appointment type."]}, status=400)
            queryset = queryset.filter(appointment_type__in=(requested, ""))
        mode = request.query_params.get("mode")
        if mode:
            if mode not in dict(MODE_CHOICES):
                return Response({"mode": ["Choose in_person or video."]}, status=400)
            queryset = queryset.filter(mode=mode)
        # Phase 19: with teleconsult switched off her app is never offered a video slot.
        if not feature_enabled(services.TELECONSULT, org_id):
            queryset = queryset.exclude(mode=MODE_VIDEO)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("starts_at", "id"), request, view=self)
        return paginator.get_paginated_response(MySlotSerializer(page, many=True).data)


class MyAppointmentListCreateView(MyAppointmentsView):
    def get(self, request):
        queryset = self.mine()
        if request.query_params.get("upcoming") in ("true", "1"):
            queryset = queryset.filter(status=Appointment.STATUS_BOOKED, starts_at__gt=timezone.now())
        if request.query_params.get("status"):
            queryset = queryset.filter(status=request.query_params["status"])
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-starts_at", "id"), request, view=self)
        return paginator.get_paginated_response(MyAppointmentSerializer(page, many=True).data)

    def post(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = BookSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            appointment = services.book(
                slot_id=data["slot"],
                patient=pregnancy.patient,
                pregnancy=pregnancy,
                appointment_type=data.get("appointment_type"),
                reason=data.get("reason") or "",
                by=request.user,
                video_terms=serializer.video_terms(),
            )
        except LookupError:
            return Response(SLOT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        except services.VideoTermsRequired as exc:
            return _terms_required(exc)
        except services.AppointmentError as exc:
            return _conflict(exc)
        return Response(MyAppointmentSerializer(self.get_mine(appointment.pk)).data, status=201)


class MyAppointmentDetailView(MyAppointmentsView):
    def get(self, request, appointment_id):
        appointment = self.get_mine(appointment_id)
        if appointment is None:
            return Response(APPOINTMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(MyAppointmentSerializer(appointment).data)


class MyAppointmentRescheduleView(MyAppointmentsView):
    def post(self, request, appointment_id):
        appointment = self.get_mine(appointment_id)
        if appointment is None:
            return Response(APPOINTMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        # A reschedule books a new slot: the same enrolment rule as booking (a
        # discharged episode or a deactivated record books nothing new).
        pregnancy = self.her_pregnancy()
        if pregnancy is None or (appointment.pregnancy_id and appointment.pregnancy_id != pregnancy.pk):
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = RescheduleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            new = services.reschedule(
                appointment,
                slot_id=serializer.validated_data["slot"],
                by=request.user,
                reason=serializer.validated_data.get("reason"),
                video_terms=serializer.video_terms(),
            )
        except LookupError:
            return Response(SLOT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        except services.VideoTermsRequired as exc:
            return _terms_required(exc)
        except services.AppointmentError as exc:
            return _conflict(exc)
        return Response(MyAppointmentSerializer(self.get_mine(new.pk)).data, status=201)


class MyAppointmentCancelView(MyAppointmentsView):
    def post(self, request, appointment_id):
        appointment = self.get_mine(appointment_id)
        if appointment is None:
            return Response(APPOINTMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if appointment.status == Appointment.STATUS_BOOKED and appointment.starts_at <= timezone.now():
            return _conflict("This appointment has already started. Please contact your hospital.")
        serializer = CancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            services.cancel(appointment, by=request.user, reason=serializer.validated_data.get("reason") or "")
        except services.AppointmentError as exc:
            return _conflict(exc)
        return Response(MyAppointmentSerializer(self.get_mine(appointment.pk)).data)


class MyAppointmentJoinView(MyAppointmentsView):
    feature_key = "teleconsult"

    def get(self, request, appointment_id):
        appointment = self.get_mine(appointment_id)
        if appointment is None:
            return Response(APPOINTMENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return _join_response(request, appointment, "patient")
