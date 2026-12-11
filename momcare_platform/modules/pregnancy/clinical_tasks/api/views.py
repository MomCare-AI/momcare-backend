"""Tasks and handovers (Phase 17, design C7). Feature key ``clinical_tasks``.

Web, every hospital staff role (reach in ``services.visible_tasks`` /
``visible_handovers``; another hospital's or another branch's row is a 404):

- ``GET|POST /api/tasks/`` (``?assigned_to=me|<staff id>&status=&patient=&due=&location=&priority=``)
- ``GET|PATCH /api/tasks/{id}/``, ``POST /api/tasks/{id}/complete/``, ``/cancel/``
- ``GET /api/handovers/prefill/?location=``
- ``GET|POST /api/handovers/`` (``?status=&location=&mine=given|received``)
- ``GET|PATCH /api/handovers/{id}/`` (draft only), ``POST …/submit/``, ``POST …/acknowledge/``
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db.models import Case, Count, IntegerField, Prefetch, Value, When
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsHospitalStaff
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin, user_location_ids
from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.core.staff.models import Staff
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.clinical_tasks import prefill, services
from momcare_platform.modules.pregnancy.clinical_tasks.api.serializers import (
    HandoverCreateSerializer,
    HandoverUpdateSerializer,
    TaskCancelSerializer,
    TaskCompleteSerializer,
    TaskCreateSerializer,
    TaskUpdateSerializer,
    handover_payload,
    task_payload,
)
from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask, HandoverItem, ShiftHandover
from momcare_platform.modules.pregnancy.shared import as_uuid, parse_day

FEATURE = "clinical_tasks"
TASK_NOT_FOUND = {"detail": "Task not found."}
HANDOVER_NOT_FOUND = {"detail": "Handover not found."}
NOT_STAFF = {"detail": "Only a staff member can write a handover.", "code": "not_staff"}
HOSPITAL_ROLES = (
    settings.ROLE_HOSPITAL_ADMIN,
    settings.ROLE_PROVIDER,
    settings.ROLE_NURSE,
    settings.ROLE_CARE_MANAGER,
)


def _error(exc: services.TaskError) -> Response:
    body: dict[str, object] = {"detail": str(exc), "code": exc.code}
    if exc.field:
        body[exc.field] = [str(exc)]
    return Response(body, status=exc.status)


def _field_error(field: str, message: str, code: str) -> Response:
    return Response({field: [message], "code": code}, status=status.HTTP_400_BAD_REQUEST)


def hospital_staff_member(organization_id, staff_id) -> Staff | None:
    """An active staff member of this hospital (assignee / recipient)."""
    pk = as_uuid(staff_id)
    if pk is None:
        return None
    return (
        Staff.objects.filter(
            pk=pk,
            is_active=True,
            user__is_active=True,
            user__organization_id=organization_id,
            user__role__code__in=HOSPITAL_ROLES,
        )
        .select_related("user")
        .first()
    )


def _people():
    return User.objects.only("id", "first_name", "last_name", "email")


def her_rows(organization_id):
    """Her patient row, only while she is this hospital's: after a transfer it
    is the receiver's, and the task or handover item falls back to the name it
    copied. Filtered here as well as by RLS (the application layer must not
    rely on the database alone)."""
    return Patient.objects.filter(organization_id=organization_id, location__organization_id=organization_id)


def with_relations(queryset, organization_id):
    # Nullable relations are LEFT joins (safe under RLS); NOT NULL authors are
    # prefetched (Phase 11 rule).
    return queryset.select_related("location", "assigned_to__user").prefetch_related(
        Prefetch("patient", queryset=her_rows(organization_id)),
        Prefetch("created_by", queryset=_people()),
        Prefetch("completed_by", queryset=_people()),
        Prefetch("cancelled_by", queryset=_people()),
    )


class TaskBase(FeatureGatedView, OrganizationScopedQuerysetMixin, APIView):
    feature_key = FEATURE
    permission_classes = [IsAuthenticated, IsHospitalStaff]

    def tasks(self):
        return services.visible_tasks(ClinicalTask.objects.all(), self.request.user)

    def task(self, task_id) -> ClinicalTask | None:
        pk = as_uuid(task_id)
        return with_relations(self.tasks().filter(pk=pk), self.request.user.organization_id).first() if pk else None

    def fresh(self, task: ClinicalTask) -> dict:
        """The payload of a task just written (re-read with its relations)."""
        return task_payload(
            with_relations(ClinicalTask.objects.filter(pk=task.pk), self.request.user.organization_id).get()
        )


_PRIORITY_RANK = Case(
    When(priority=ClinicalTask.PRIORITY_URGENT, then=Value(0)),
    When(priority=ClinicalTask.PRIORITY_SOON, then=Value(1)),
    default=Value(2),
    output_field=IntegerField(),
)
_STATUS_RANK = Case(
    When(status=ClinicalTask.STATUS_OPEN, then=Value(0)), default=Value(1), output_field=IntegerField()
)


class TaskListCreateView(TaskBase):
    def get(self, request):
        queryset = self.tasks()
        params = request.query_params
        assigned = params.get("assigned_to")
        if assigned == "me":
            staff = getattr(request.user, "staff", None)
            queryset = queryset.filter(assigned_to=staff) if staff is not None else queryset.none()
        elif assigned:
            pk = as_uuid(assigned)
            if pk is None:
                return _field_error("assigned_to", "Use 'me' or a staff id.", "bad_filter")
            queryset = queryset.filter(assigned_to_id=pk)
        state = params.get("status")
        if state:
            if state not in dict(ClinicalTask.STATUS_CHOICES):
                return _field_error("status", f"Unknown status {state!r}.", "bad_filter")
            queryset = queryset.filter(status=state)
        for field in ("patient", "location"):
            value = params.get(field)
            if value:
                pk = as_uuid(value)
                if pk is None:
                    return _field_error(field, "Not an id.", "bad_filter")
                queryset = queryset.filter(**{f"{field}_id": pk})
        priority = params.get("priority")
        if priority:
            if priority not in dict(ClinicalTask.PRIORITY_CHOICES):
                return _field_error("priority", f"Unknown priority {priority!r}.", "bad_filter")
            queryset = queryset.filter(priority=priority)
        due = params.get("due")
        if due:
            now = timezone.now()
            today_end = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            if due == "overdue":
                queryset = queryset.filter(status=ClinicalTask.STATUS_OPEN, due_at__lt=now)
            elif due == "today":
                queryset = queryset.filter(due_at__gte=now, due_at__lt=today_end)
            elif due == "upcoming":
                queryset = queryset.filter(due_at__gte=today_end)
            elif due == "none":
                queryset = queryset.filter(due_at__isnull=True)
            else:
                return _field_error("due", "Use overdue, today, upcoming or none.", "bad_filter")
        ordered = queryset.annotate(_s=_STATUS_RANK, _p=_PRIORITY_RANK).order_by(
            "_s", "_p", "due_at", "-created_at", "id"
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(with_relations(ordered, request.user.organization_id), request, view=self)
        return paginator.get_paginated_response([task_payload(t) for t in page])

    def post(self, request):
        serializer = TaskCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = request.user
        org_id = user.organization_id

        patient = pregnancy = None
        if data.get("pregnancy"):
            pregnancy = (
                Pregnancy.objects.filter(pk=data["pregnancy"], patient__location__organization_id=org_id)
                .select_related("patient")
                .first()
            )
            if pregnancy is None:
                return _field_error("pregnancy", "No such pregnancy at your hospital.", "pregnancy_not_found")
            patient = pregnancy.patient
            if data.get("patient") and data["patient"] != patient.pk:
                return _field_error("patient", "That pregnancy is not hers.", "pregnancy_mismatch")
        elif data.get("patient"):
            patient = Patient.objects.filter(pk=data["patient"], location__organization_id=org_id).first()
            if patient is None:
                return _field_error("patient", "No such patient at your hospital.", "patient_not_found")
            pregnancy = patient.pregnancies.filter(status=Pregnancy.STATUS_ACTIVE).first()

        location = None
        if data.get("location"):
            location = services.allowed_location(user, data["location"])
            if location is None:
                return _field_error("location", "Not one of your hospital's branches you cover.", "location_not_found")
        elif patient is not None:
            location = services.allowed_location(user, patient.location_id)
            if location is None:
                return _field_error(
                    "location", "Her branch is not one you cover: choose a location.", "location_required"
                )
        else:
            mine = user_location_ids(user)
            location = services.allowed_location(user, mine[0]) if len(mine) == 1 else None
            if location is None:
                return _field_error("location", "Choose the branch this task belongs to.", "location_required")

        assignee = None
        if data.get("assigned_to"):
            assignee = hospital_staff_member(org_id, data["assigned_to"])
            if assignee is None:
                return _field_error("assigned_to", "No such active staff member at your hospital.", "staff_not_found")

        task = services.create_task(
            organization_id=org_id,
            location=location,
            title=data["title"],
            detail=data.get("detail", ""),
            priority=data.get("priority", ClinicalTask.PRIORITY_ROUTINE),
            due_at=data.get("due_at"),
            assigned_to=assignee,
            patient=patient,
            pregnancy=pregnancy,
            created_by=user,
        )
        return Response(self.fresh(task), status=status.HTTP_201_CREATED)


class TaskDetailView(TaskBase):
    def get(self, request, task_id):
        task = self.task(task_id)
        if task is None:
            return Response(TASK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(task_payload(task))

    def patch(self, request, task_id):
        task = self.task(task_id)
        if task is None:
            return Response(TASK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = TaskUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        changes = dict(serializer.validated_data)
        if "assigned_to" in changes and changes["assigned_to"] is not None:
            changes["assigned_to"] = hospital_staff_member(request.user.organization_id, changes["assigned_to"])
            if changes["assigned_to"] is None:
                return _field_error("assigned_to", "No such active staff member at your hospital.", "staff_not_found")
        try:
            services.update_task(task, changes, by=request.user)
        except services.TaskError as exc:
            return _error(exc)
        return Response(self.fresh(task))


class TaskCompleteView(TaskBase):
    def post(self, request, task_id):
        task = self.task(task_id)
        if task is None:
            return Response(TASK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = TaskCompleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            services.complete_task(task, by=request.user, note=serializer.validated_data.get("note", ""))
        except services.TaskError as exc:
            return _error(exc)
        return Response(self.fresh(task))


class TaskCancelView(TaskBase):
    def post(self, request, task_id):
        task = self.task(task_id)
        if task is None:
            return Response(TASK_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = TaskCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            services.cancel_task(task, by=request.user, reason=serializer.validated_data["reason"])
        except services.TaskError as exc:
            return _error(exc)
        return Response(self.fresh(task))


# ── Handovers ────────────────────────────────────────────────────────────────


class HandoverBase(TaskBase):
    def handovers(self):
        return services.visible_handovers(ShiftHandover.objects.all(), self.request.user)

    def handover(self, handover_id) -> ShiftHandover | None:
        pk = as_uuid(handover_id)
        if pk is None:
            return None
        return self._with_people(self.handovers().filter(pk=pk)).first()

    @staticmethod
    def _with_people(queryset):
        return queryset.select_related("location", "from_staff__user", "to_staff__user").prefetch_related(
            Prefetch("acknowledged_by", queryset=_people())
        )

    def fresh_handover(self, handover: ShiftHandover) -> dict:
        """The detail of a handover just written (re-read with its people)."""
        return self.detail_body(self._with_people(ShiftHandover.objects.filter(pk=handover.pk)).get())

    def detail_body(self, handover: ShiftHandover) -> dict:
        items = list(
            HandoverItem.objects.filter(handover=handover)
            .prefetch_related(Prefetch("patient", queryset=her_rows(self.request.user.organization_id)))
            .order_by("position")
        )
        task_ids = {pk for item in items for pk in item.task_ids}
        tasks = {
            str(t.pk): t
            for t in services.visible_tasks(ClinicalTask.objects.filter(pk__in=task_ids), self.request.user)
        }
        return handover_payload(handover, items=items, tasks_by_id=tasks)

    def resolve_items(self, raw_items) -> tuple[list[dict] | None, Response | None]:
        """Each item's patient (this hospital's: patients are not branch-scoped
        for clinicians anywhere else either, and she may have moved branch
        during the shift) and its task ids (this hospital's tasks about her
        that the author sees)."""
        user = self.request.user
        org_id = user.organization_id
        patients_qs = her_rows(org_id)
        wanted = [item["patient"] for item in raw_items]
        found = {p.pk: p for p in patients_qs.filter(pk__in=wanted)}
        all_task_ids = {pk for item in raw_items for pk in item.get("task_ids", [])}
        tasks = {
            t.pk: t
            for t in services.visible_tasks(ClinicalTask.objects.filter(pk__in=all_task_ids), user).only(
                "id", "patient_id"
            )
        }
        resolved = []
        for index, item in enumerate(raw_items):
            patient = found.get(item["patient"])
            if patient is None:
                return None, Response(
                    {"items": {str(index): {"patient": ["No such patient at your hospital."]}}},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            for pk in item.get("task_ids", []):
                task = tasks.get(pk)
                if task is None or task.patient_id != patient.pk:
                    return None, Response(
                        {"items": {str(index): {"task_ids": [f"Task {pk} is not one of her tasks you can see."]}}},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            resolved.append({**item, "patient": patient})
        return resolved, None

    def resolve_recipient(self, value) -> tuple[Staff | None, Response | None]:
        if value is None:
            return None, None
        recipient = hospital_staff_member(self.request.user.organization_id, value)
        if recipient is None:
            return None, _field_error("to_staff", "No such active staff member at your hospital.", "staff_not_found")
        if recipient.user_id == self.request.user.pk:
            return None, _field_error("to_staff", "Hand over to someone else.", "own_handover")
        return recipient, None


class HandoverPrefillView(HandoverBase):
    def get(self, request):
        location = services.allowed_location(request.user, as_uuid(request.query_params.get("location")))
        if location is None:
            return Response({"detail": "Location not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(prefill.handover_prefill(location, user=request.user))


class HandoverListCreateView(HandoverBase):
    def get(self, request):
        queryset = self.handovers()
        params = request.query_params
        state = params.get("status")
        if state:
            if state not in dict(ShiftHandover.STATUS_CHOICES):
                return _field_error("status", f"Unknown status {state!r}.", "bad_filter")
            queryset = queryset.filter(status=state)
        location = params.get("location")
        if location:
            pk = as_uuid(location)
            if pk is None:
                return _field_error("location", "Not an id.", "bad_filter")
            queryset = queryset.filter(location_id=pk)
        mine = params.get("mine")
        staff = getattr(request.user, "staff", None)
        if mine in ("given", "received"):
            field = "from_staff" if mine == "given" else "to_staff"
            queryset = queryset.filter(**{field: staff}) if staff is not None else queryset.none()
        elif mine:
            return _field_error("mine", "Use given or received.", "bad_filter")
        day, error = parse_day(params.get("date"), field="date")
        if error:
            return error
        if day is not None:
            queryset = queryset.filter(shift_end__date=day)
        queryset = (
            queryset.select_related("location", "from_staff__user", "to_staff__user")
            .prefetch_related(Prefetch("acknowledged_by", queryset=_people()))
            .annotate(item_count=Count("items"))
            .order_by("-shift_end", "id")
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([handover_payload(h) for h in page])

    def post(self, request):
        staff = getattr(request.user, "staff", None)
        if staff is None:
            return Response(NOT_STAFF, status=status.HTTP_403_FORBIDDEN)
        serializer = HandoverCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        location = services.allowed_location(request.user, data.pop("location"))
        if location is None:
            return _field_error("location", "Not one of your hospital's branches you cover.", "location_not_found")
        recipient, error = self.resolve_recipient(data.get("to_staff"))
        if error:
            return error
        data["to_staff"] = recipient
        items, error = self.resolve_items(data.pop("items", None) or [])
        if error:
            return error
        handover = services.create_handover(
            organization_id=request.user.organization_id,
            location=location,
            from_staff=staff,
            data=data,
            items=items or [],
        )
        return Response(self.fresh_handover(handover), status=status.HTTP_201_CREATED)


class HandoverDetailView(HandoverBase):
    def get(self, request, handover_id):
        handover = self.handover(handover_id)
        if handover is None:
            return Response(HANDOVER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(self.detail_body(handover))

    def patch(self, request, handover_id):
        handover = self.handover(handover_id)
        if handover is None:
            return Response(HANDOVER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        staff = getattr(request.user, "staff", None)
        if staff is None or handover.from_staff_id != staff.pk:
            return Response(
                {"detail": "Only its author can change a handover.", "code": "not_author"},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = HandoverUpdateSerializer(data=request.data, context={"instance": handover})
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        if "to_staff" in data:
            data["to_staff"], error = self.resolve_recipient(data["to_staff"])
            if error:
                return error
        items = None
        if "items" in data:
            items, error = self.resolve_items(data.pop("items") or [])
            if error:
                return error
        try:
            services.update_handover(handover, data, items)
        except services.TaskError as exc:
            return _error(exc)
        return Response(self.fresh_handover(handover))


class HandoverSubmitView(HandoverBase):
    def post(self, request, handover_id):
        handover = self.handover(handover_id)
        if handover is None:
            return Response(HANDOVER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        staff = getattr(request.user, "staff", None)
        if staff is None or handover.from_staff_id != staff.pk:
            return Response(
                {"detail": "Only its author can submit a handover.", "code": "not_author"},
                status=status.HTTP_403_FORBIDDEN,
            )
        try:
            services.submit_handover(handover, by=request.user)
        except services.TaskError as exc:
            return _error(exc)
        return Response(self.fresh_handover(handover))


class HandoverAcknowledgeView(HandoverBase):
    def post(self, request, handover_id):
        handover = self.handover(handover_id)
        if handover is None:
            return Response(HANDOVER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            services.acknowledge_handover(handover, by=request.user)
        except services.TaskError as exc:
            return _error(exc)
        return Response(self.fresh_handover(handover))
