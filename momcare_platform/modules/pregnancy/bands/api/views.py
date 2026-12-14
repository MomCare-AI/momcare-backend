"""The band programme API (Phase 10A).

- NGO portal (``/api/ngo/...``): dashboard, bands, band applications, tasks.
  Every view composes ``NgoScopedQuerysetMixin`` and is reached with a token
  whose request sets only ``app.current_ngo_id``: another NGO's band is a 404,
  and no hospital row is readable at all.
- Her app: ``/api/my-band-applications/`` -- allowed before enrolment (D18),
  under ``bypass_rls()`` filtered on her own account (``PatientSelfView``'s
  pattern), since she may have no hospital yet.
- The hospital: ``/api/band-applications/`` -- apply for one of its patients
  and list its own applications (``OrganizationScopedQuerysetMixin``).
"""

from __future__ import annotations

from datetime import timedelta

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count, Prefetch, Q
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.countries import is_country_code
from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsHospitalStaff, IsNgoMember, IsPatient
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin, OrganizationScopedQuerysetMixin
from momcare_platform.core.ngo.api.serializers import resolve_area
from momcare_platform.core.ngo.models import Ngo, NgoServiceArea
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.bands import services
from momcare_platform.modules.pregnancy.bands.api.serializers import (
    TASK_RELATED,
    AddBandsSerializer,
    AllocateSerializer,
    EligibilitySerializer,
    HospitalApplicationSerializer,
    LendSerializer,
    MyApplicationSerializer,
    NoteSerializer,
    ReasonSerializer,
    TaskUpdateSerializer,
    application_payload,
    band_payload,
    my_application_payload,
    task_payload,
)
from momcare_platform.modules.pregnancy.bands.models import BandApplication, BandEvent, BandLoan, NgoTask
from momcare_platform.modules.pregnancy.vitals.models import Device

BAND_NOT_FOUND = {"detail": "Band not found."}
APPLICATION_NOT_FOUND = {"detail": "Band application not found."}
TASK_NOT_FOUND = {"detail": "Task not found."}


def error_response(exc: services.BandError) -> Response:
    body: dict = {"detail": str(exc), "code": exc.code}
    if exc.field:
        body[exc.field] = [str(exc)]
    return Response(body, status=exc.status)


def _get(queryset, pk):
    try:
        return queryset.get(pk=pk)
    except queryset.model.DoesNotExist, DjangoValidationError, ValueError:
        return None


class NgoView(NgoScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsNgoMember]

    def paginate(self, rows_or_queryset, build):
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(rows_or_queryset, self.request, view=self)
        return paginator.get_paginated_response([build(row) for row in page])


# ── Bands ───────────────────────────────────────────────────────────────────


def _events_prefetch():
    return Prefetch("band_events", queryset=BandEvent.objects.order_by("created_at", "id"), to_attr="ordered_events")


def _loans_prefetch():
    return Prefetch(
        "band_loans",
        queryset=BandLoan.objects.filter(returned_at__isnull=True).select_related("application"),
        to_attr="open_loans",
    )


class NgoBandBase(NgoView):
    ngo_lookup = "owner_ngo"

    def bands(self):
        return self.scope_to_ngo(Device.objects.all()).select_related("model")

    def get_band(self, band_id):
        return _get(self.bands(), band_id)

    def band_body(self, device: Device) -> dict:
        device = self.bands().prefetch_related(_events_prefetch()).get(pk=device.pk)
        return band_payload(device, events=getattr(device, "ordered_events", None))


class NgoBandListView(NgoBandBase):
    """``GET /api/ngo/bands/`` -- the NGO's inventory, with live status.
    ``?status=in_stock,deployed,offline,low_battery,recall_pending,returned,
    retired`` (display statuses), ``?batch=``, ``?search=`` (serial).
    ``POST {batch, quantity | serials[], model?}`` adds a batch, in stock."""

    def get(self, request):
        queryset = self.bands().prefetch_related(_events_prefetch(), _loans_prefetch()).order_by("serial_number")
        if request.query_params.get("batch"):
            queryset = queryset.filter(ngo_batch=request.query_params["batch"])
        search = (request.query_params.get("search") or "").strip()
        if search:
            queryset = queryset.filter(serial_number__icontains=search)
        now = timezone.now()
        devices = list(queryset)
        # Every band's display status is derived, so the whole inventory is
        # built before the status filter; her consent is read once for all.
        snapshot = services.consent_snapshot(loans=[loan for d in devices for loan in d.open_loans])
        rows = [
            band_payload(
                d,
                loan=(d.open_loans[0] if d.open_loans else None),
                events=d.ordered_events,
                now=now,
                snapshot=snapshot,
            )
            for d in devices
        ]
        wanted = [s for s in (request.query_params.get("status") or "").split(",") if s]
        if wanted:
            rows = [r for r in rows if r["status"] in wanted]
        return self.paginate(rows, lambda r: r)

    def post(self, request):
        serializer = AddBandsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        ngo = Ngo.objects.get(pk=request.user.ngo_id)
        try:
            created = services.add_bands(
                ngo,
                batch=data["batch"],
                by=request.user,
                quantity=data.get("quantity"),
                serials=data.get("serials"),
                model=data.get("model"),
            )
        except services.BandError as exc:
            return error_response(exc)
        return Response(
            {"count": len(created), "results": [self.band_body(d) for d in created]}, status=status.HTTP_201_CREATED
        )


class NgoBandDetailView(NgoBandBase):
    def get(self, request, band_id):
        device = self.get_band(band_id)
        if device is None:
            return Response(BAND_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(self.band_body(device))


class NgoBandActionView(NgoBandBase):
    """``POST /api/ngo/bands/{id}/recall|return|restock|retire|lend/``."""

    band_action = ""

    def post(self, request, band_id):
        device = self.get_band(band_id)
        if device is None:
            return Response(BAND_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            if self.band_action == "recall":
                body = ReasonSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.request_recall(device, reason=body.validated_data["reason"], by=request.user)
            elif self.band_action == "return":
                body = NoteSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.mark_returned(device, by=request.user, note=body.validated_data["note"])
            elif self.band_action == "restock":
                services.restock(device, by=request.user)
            elif self.band_action == "retire":
                body = ReasonSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.retire(device, reason=body.validated_data["reason"], by=request.user)
            elif self.band_action == "lend":
                body = LendSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                data = body.validated_data
                services.lend_to_hospital(
                    device,
                    organization_id=data["organization"],
                    by=request.user,
                    subsidy_level=data["subsidy_level"],
                    due_back_on=data.get("due_back_on"),
                    note=data["note"],
                )
        except services.BandError as exc:
            return error_response(exc)
        return Response(self.band_body(device))


class NgoHospitalPickerView(NgoView):
    """``GET /api/ngo/hospitals/?search=`` -- approved hospitals (name and
    city only) to lend a band to. Read through the bypass: an NGO session
    cannot see hospital rows, and nothing but these two fields leaves.

    Phase 21: ``?purpose=referral`` lists only hospitals that accept community
    referrals (their ``community_referrals`` switch on), with their branch
    names, for the referral form."""

    def get(self, request):
        from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

        search = (request.query_params.get("search") or "").strip()
        if request.query_params.get("purpose") == "referral":
            from momcare_platform.modules.pregnancy.community.referrals import accepting_hospitals  # noqa: PLC0415

            found = accepting_hospitals(search)
            return Response({"count": len(found), "results": found})
        with bypass_rls():
            queryset = Organization.objects.filter(status=Organization.STATUS_APPROVED, is_active=True)
            if search:
                queryset = queryset.filter(Q(name__icontains=search) | Q(city__icontains=search))
            rows = [
                {"id": str(pk), "name": name, "city": city}
                for pk, name, city in queryset.order_by("name").values_list("pk", "name", "city")[:50]
            ]
        return Response({"count": len(rows), "results": rows})


# ── Band applications (NGO) ─────────────────────────────────────────────────


class NgoApplicationBase(NgoView):
    def applications(self):
        return self.scope_to_ngo(BandApplication.objects.all()).select_related("admin1", "admin2", "allocated_device")

    def get_application(self, application_id):
        return _get(self.applications(), application_id)


class NgoApplicationListView(NgoApplicationBase):
    """``GET /api/ngo/band-applications/`` -- ``?status=pending|approved|
    rejected``, ``?source=mother_app|hospital``, ``?allocated=true|false``."""

    def get(self, request):
        queryset = self.applications().order_by("-created_at", "-id")
        params = request.query_params
        if params.get("status") in dict(BandApplication.STATUS_CHOICES):
            queryset = queryset.filter(status=params["status"])
        if params.get("source") in dict(BandApplication.SOURCE_CHOICES):
            queryset = queryset.filter(source=params["source"])
        if params.get("allocated") in ("true", "false"):
            queryset = queryset.filter(allocated_device__isnull=params["allocated"] == "false")
        paginator = DefaultPagination()
        page = list(paginator.paginate_queryset(queryset, request, view=self))
        snapshot = services.consent_snapshot(applications=page)
        return paginator.get_paginated_response([application_payload(a, snapshot) for a in page])


class NgoApplicationDetailView(NgoApplicationBase):
    """``GET``; ``PATCH {eligibility_notes}`` -- the NGO's own notes."""

    def get(self, request, application_id):
        application = self.get_application(application_id)
        if application is None:
            return Response(APPLICATION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(application_payload(application))

    def patch(self, request, application_id):
        application = self.get_application(application_id)
        if application is None:
            return Response(APPLICATION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        body = EligibilitySerializer(data=request.data)
        body.is_valid(raise_exception=True)
        application.eligibility_notes = body.validated_data["eligibility_notes"].strip()
        application.save(update_fields=["eligibility_notes", "updated_at"])
        return Response(application_payload(application))


class NgoApplicationActionView(NgoApplicationBase):
    """``POST .../band-applications/{id}/approve|reject/ {note}`` (reject
    needs a reason) and ``.../allocate/ {band?, subsidy_level, due_back_on?}``."""

    application_action = ""

    def post(self, request, application_id):
        application = self.get_application(application_id)
        if application is None:
            return Response(APPLICATION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            if self.application_action in ("approve", "reject"):
                body = NoteSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                services.decide_application(
                    application,
                    approve=self.application_action == "approve",
                    note=body.validated_data["note"],
                    by=request.user,
                )
            else:
                body = AllocateSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                data = body.validated_data
                band = None
                if data.get("band"):
                    band = _get(self.scope_to_ngo_bands(), data["band"])
                    if band is None:
                        return Response(
                            {"band": ["That band is not in stock."], "code": "band_not_in_stock"},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                services.allocate(
                    application,
                    by=request.user,
                    device=band,
                    subsidy_level=data["subsidy_level"],
                    due_back_on=data.get("due_back_on"),
                )
        except services.BandError as exc:
            return error_response(exc)
        return Response(application_payload(self.get_application(application.pk)))

    def scope_to_ngo_bands(self):
        return Device.objects.filter(owner_ngo_id=self.request.user.ngo_id)


# ── Tasks ───────────────────────────────────────────────────────────────────


class NgoTaskBase(NgoView):
    def tasks(self):
        return self.scope_to_ngo(NgoTask.objects.all()).select_related(*TASK_RELATED)

    def get_task(self, task_id):
        return _get(self.tasks(), task_id)


class NgoTaskListView(NgoTaskBase):
    """``GET /api/ngo/tasks/`` -- open first by due date. ``?status=open,
    in_progress`` (comma list; default the open ones, ``all`` for every
    status), ``?type=``, ``?assigned_to=me|unassigned|<user id>``,
    ``?overdue=true``."""

    def get(self, request):
        params = request.query_params
        queryset = self.tasks().order_by("due_at", "created_at")
        wanted = (params.get("status") or ",".join(NgoTask.OPEN_STATUSES)).split(",")
        if "all" not in wanted:
            queryset = queryset.filter(status__in=[s for s in wanted if s in dict(NgoTask.STATUS_CHOICES)])
        if params.get("type") in dict(NgoTask.TYPE_CHOICES):
            queryset = queryset.filter(task_type=params["type"])
        assigned = params.get("assigned_to")
        if assigned == "me":
            queryset = queryset.filter(assigned_to=request.user)
        elif assigned == "unassigned":
            queryset = queryset.filter(assigned_to__isnull=True)
        elif assigned:
            queryset = queryset.filter(assigned_to_id=assigned) if _is_uuid(assigned) else queryset.none()
        if params.get("overdue") == "true":
            queryset = queryset.filter(status__in=NgoTask.OPEN_STATUSES, due_at__lt=timezone.now())
        return self.paginate(queryset, task_payload)


def _is_uuid(value) -> bool:
    import uuid  # noqa: PLC0415

    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


class NgoTaskDetailView(NgoTaskBase):
    """``GET``; ``PATCH {status?, assigned_to?, resolution_note?}``. A
    coordinator works unassigned tasks and their own; an admin any."""

    def get(self, request, task_id):
        task = self.get_task(task_id)
        if task is None:
            return Response(TASK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(task_payload(task))

    def patch(self, request, task_id):
        # Locked: a PATCH racing "complete" re-opened the finished task.
        task = _get(self.tasks().select_for_update(of=("self",)), task_id)
        if task is None:
            return Response(TASK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if not services.can_work_task(request.user, task):
            return Response(
                {"detail": "This task is assigned to someone else.", "code": "not_your_task"},
                status=status.HTTP_403_FORBIDDEN,
            )
        if task.status not in NgoTask.OPEN_STATUSES:
            return Response(
                {"detail": "This task is already closed.", "code": "already_closed"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        body = TaskUpdateSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        fields = ["updated_at"]
        if "assigned_to" in data:
            if data["assigned_to"] is None:
                task.assigned_to = None
            else:
                # Scoped to this NGO's own active members: another NGO's
                # member (or anyone else) is simply not found.
                member = self.scope_to_ngo(User.objects.filter(is_active=True)).filter(pk=data["assigned_to"]).first()
                if member is None:
                    return Response(
                        {"assigned_to": ["Choose an active member of your NGO."]}, status=status.HTTP_400_BAD_REQUEST
                    )
                task.assigned_to = member
            fields.append("assigned_to")
        if "status" in data:
            task.status = data["status"]
            fields.append("status")
        if "resolution_note" in data:
            task.resolution_note = data["resolution_note"].strip()
            fields.append("resolution_note")
        task.save(update_fields=fields)
        return Response(task_payload(self.get_task(task.pk)))


class NgoTaskCompleteView(NgoTaskBase):
    """``POST /api/ngo/tasks/{id}/complete/ {note}``."""

    def post(self, request, task_id):
        task = self.get_task(task_id)
        if task is None:
            return Response(TASK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if not services.can_work_task(request.user, task):
            return Response(
                {"detail": "This task is assigned to someone else.", "code": "not_your_task"},
                status=status.HTTP_403_FORBIDDEN,
            )
        body = NoteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            services.complete_task(task, by=request.user, note=body.validated_data["note"])
        except services.BandError as exc:
            return error_response(exc)
        return Response(task_payload(self.get_task(task.pk)))


# ── Dashboard ───────────────────────────────────────────────────────────────


class NgoDashboardView(NgoView):
    """``GET /api/ngo/dashboard/`` -- counts only: bands by status (live),
    applications, loans, tasks, members, service areas. Nothing about any
    mother beyond a number."""

    def get(self, request):
        now = timezone.now()
        ngo_id = request.user.ngo_id
        bands = Device.objects.filter(owner_ngo_id=ngo_id).prefetch_related(_loans_prefetch())
        band_counts = dict.fromkeys(services.DISPLAY_STATUSES, 0)
        for device in bands:
            open_loans = getattr(device, "open_loans", [])
            loan = open_loans[0] if open_loans else None
            band_counts[services.live_status(device, loan, now=now)] += 1
        band_counts["total"] = sum(band_counts.values())
        applications = BandApplication.objects.filter(ngo_id=ngo_id)
        app_counts = dict(applications.values_list("status").annotate(n=Count("pk")).order_by())
        loans = BandLoan.objects.filter(ngo_id=ngo_id, returned_at__isnull=True)
        tasks = NgoTask.objects.filter(ngo_id=ngo_id, status__in=NgoTask.OPEN_STATUSES)
        needs_attention = (
            band_counts[services.LIVE_OFFLINE]
            + band_counts[services.LIVE_LOW_BATTERY]
            + band_counts[Device.NGO_RECALL_PENDING]
        )
        return Response(
            {
                "generated_at": now,
                "bands": band_counts,
                # The frontend's NgoBandSummary.
                "band_summary": {
                    "in_stock": band_counts[Device.NGO_IN_STOCK],
                    "deployed": band_counts[Device.NGO_DEPLOYED]
                    + band_counts[services.LIVE_OFFLINE]
                    + band_counts[services.LIVE_LOW_BATTERY],
                    "needs_attention": needs_attention,
                    "pending_applications": app_counts.get(BandApplication.STATUS_PENDING, 0),
                },
                "applications": {
                    "pending": app_counts.get(BandApplication.STATUS_PENDING, 0),
                    "approved": app_counts.get(BandApplication.STATUS_APPROVED, 0),
                    "rejected": app_counts.get(BandApplication.STATUS_REJECTED, 0),
                    "awaiting_band": applications.filter(
                        status=BandApplication.STATUS_APPROVED, allocated_device__isnull=True
                    ).count(),
                },
                "loans": {
                    "open": loans.count(),
                    "to_mothers": loans.filter(borrower_kind=BandLoan.BORROWER_MOTHER).count(),
                    "to_hospitals": loans.filter(borrower_kind=BandLoan.BORROWER_HOSPITAL).count(),
                    "due_back_this_week": loans.filter(
                        due_back_on__isnull=False, due_back_on__lte=(now + timedelta(days=7)).date()
                    ).count(),
                },
                "tasks": {
                    "open": tasks.count(),
                    "overdue": tasks.filter(due_at__lt=now).count(),
                    "unassigned": tasks.filter(assigned_to__isnull=True).count(),
                },
                "members": {
                    "active": User.objects.filter(ngo_id=ngo_id, is_active=True).count(),
                    "invites_pending": User.objects.filter(
                        ngo_id=ngo_id, is_active=True, requires_password_reset=True
                    ).count(),
                },
                "service_areas": NgoServiceArea.objects.filter(ngo_id=ngo_id, is_active=True).count(),
                **_phase_10b_counts(request.user, now),
            }
        )


def _phase_10b_counts(user, now) -> dict:
    """Emergencies, ambulances, camps, programmes and the frontend's
    ``NgoDashboardSummary`` (activePrograms, registeredBeneficiaries,
    reportsAvailable, unreadMessages). Imported here, not at the top: the
    outreach and emergency modules import this one."""
    from momcare_platform.core.notifications.models import Notification  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.emergencies import services as emergency_services  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.emergencies.models import Ambulance, EmergencyCase  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.outreach.services import active_counts  # noqa: PLC0415

    ngo_id = user.ngo_id
    incoming = (
        EmergencyCase.objects.filter(
            status=EmergencyCase.STATUS_REQUESTED, offers__ngo_id=ngo_id, offers__declined_at__isnull=True
        )
        .distinct()
        .count()
    )
    owned_open = EmergencyCase.objects.filter(owner_ngo_id=ngo_id, status__in=EmergencyCase.OPEN_STATUSES).count()
    busy = emergency_services.busy_ambulance_ids(ngo_id)
    fleet = dict.fromkeys(Ambulance.DISPLAY_STATUSES, 0)
    for ambulance in Ambulance.objects.filter(ngo_id=ngo_id, is_active=True):
        fleet[emergency_services.ambulance_display_status(ambulance, busy_ids=busy)] += 1
    outreach = active_counts(ngo_id)
    unread_messages = Notification.objects.filter(
        recipient=user, ngo_id=ngo_id, is_read=False, notification_type=Notification.TYPE_COORDINATION_NOTE
    ).count()
    verified = Ngo.objects.filter(pk=ngo_id).values_list("verified_at", flat=True).first()
    # One monthly report per calendar month since verification (the current
    # month included): what the Reports page can generate.
    months = ((now.year - verified.year) * 12 + now.month - verified.month + 1) if verified else 1
    return {
        "emergencies": {"incoming": incoming, "open": owned_open},
        "ambulances": fleet,
        "camps": {"upcoming": outreach["upcoming_camps"]},
        "programmes": {"active": outreach["active_programmes"]},
        "beneficiaries": {"active": outreach["registered_beneficiaries"]},
        # The frontend's NgoDashboardSummary, in snake case.
        "summary": {
            "active_programs": outreach["active_programmes"],
            "registered_beneficiaries": outreach["registered_beneficiaries"],
            "reports_available": max(months, 1),
            "unread_messages": unread_messages,
        },
    }


# ── Her app ─────────────────────────────────────────────────────────────────


class MyBandApplicationView(FeatureGatedView, APIView):
    """``GET /api/my-band-applications/``; ``POST {ngo, admin1, admin2?,
    country_code?, note?, consent: true}`` -- "Apply for a Band". Allowed
    before she is enrolled at any hospital (D18). Runs under the bypass and
    filters on her own account: she may have no hospital, and an NGO row is no
    hospital's."""

    # Phase 16 switch: her hospital's, once she is enrolled (before, nothing to switch).
    feature_key = "ngo_band_applications"

    permission_classes = [IsAuthenticated, IsPatient]

    def get(self, request):
        with bypass_rls():
            queryset = (
                BandApplication.objects.filter(applicant_user=request.user)
                .select_related("ngo", "admin1", "admin2", "allocated_device")
                .order_by("-created_at")
            )
            paginator = DefaultPagination()
            page = paginator.paginate_queryset(queryset, request, view=self)
            data = [my_application_payload(a, a.ngo.name) for a in page]
        return paginator.get_paginated_response(data)

    def post(self, request):
        body = MyApplicationSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        ngo = services.verified_ngo(data["ngo"])
        if ngo is None:
            return Response({"detail": "NGO not found.", "ngo": ["Choose an NGO from the list."]}, status=404)
        code = (data.get("country_code") or ngo.country_code).upper()
        if not is_country_code(code):
            return Response({"country_code": ["Unknown country code."]}, status=status.HTTP_400_BAD_REQUEST)
        admin1, admin2 = resolve_area(code, data["admin1"], data.get("admin2"))
        try:
            application = services.submit_mother_application(
                request.user,
                ngo=ngo,
                admin1=admin1,
                admin2=admin2,
                country_code=code,
                note=data["note"],
                consent=data["consent"],
            )
        except services.BandError as exc:
            return error_response(exc)
        with bypass_rls():
            body_out = my_application_payload(application, ngo.name)
        return Response(body_out, status=status.HTTP_201_CREATED)


# ── The hospital ────────────────────────────────────────────────────────────


def hospital_application_payload(application: BandApplication, ngo_name: str) -> dict:
    """The hospital's view of its own application: status only, no NGO
    internals (eligibility notes stay the NGO's)."""
    return {
        "id": str(application.pk),
        "ngo": {"id": str(application.ngo_id), "name": ngo_name},
        "applicant_name": application.applicant_name,
        "status": application.status,
        "requested_at": application.created_at,
        "decided_at": application.decided_at,
        "decision_note": application.decision_note,
        "band_allocated": application.allocated_device_id is not None,
        "allocated_at": application.allocated_at,
    }


class HospitalBandApplicationView(FeatureGatedView, OrganizationScopedQuerysetMixin, APIView):
    """``GET /api/band-applications/`` -- this hospital's applications;
    ``POST {patient, ngo, note?, consent_confirmed?}`` -- apply for one of its
    patients (her consent on record, or confirmed now and recorded via staff)."""

    feature_key = "ngo_band_applications"

    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def _names(self, ngo_ids) -> dict:
        with bypass_rls():
            return {str(pk): name for pk, name in Ngo.objects.filter(pk__in=ngo_ids).values_list("pk", "name")}

    def get(self, request):
        queryset = self.scope_to_organization(BandApplication.objects.all()).order_by("-created_at")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        names = self._names({a.ngo_id for a in page})
        return paginator.get_paginated_response(
            [hospital_application_payload(a, names.get(str(a.ngo_id), "")) for a in page]
        )

    def post(self, request):
        body = HospitalApplicationSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        organization = request.user.organization
        patient = _get(
            self.scope_to_organization_patients(Patient.objects.select_related("location", "admin1", "admin2")),
            data["patient"],
        )
        if patient is None:
            return Response({"detail": "Patient not found."}, status=status.HTTP_404_NOT_FOUND)
        ngo = services.verified_ngo(data["ngo"])
        if ngo is None:
            return Response({"detail": "NGO not found."}, status=status.HTTP_404_NOT_FOUND)
        try:
            application = services.submit_hospital_application(
                organization,
                patient,
                ngo=ngo,
                by=request.user,
                note=data["note"],
                consent_confirmed=data["consent_confirmed"],
            )
        except services.BandError as exc:
            return error_response(exc)
        return Response(hospital_application_payload(application, ngo.name), status=status.HTTP_201_CREATED)

    def scope_to_organization_patients(self, queryset):
        org_id = self.request.user.organization_id
        if org_id is None:
            return queryset.none()
        return queryset.filter(location__organization_id=org_id, is_active=True)
