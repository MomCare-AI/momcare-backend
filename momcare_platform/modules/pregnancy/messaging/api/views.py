"""Care messages (docs/design/2026-12-21-care-messaging-design.md). Feature key
``care_messages`` (403 ``feature_disabled`` at a hospital that switched it off).

Her app (patient accounts, enrolled only: 403 ``enrolment_required`` before):

- ``GET /api/my-messages/`` -- her conversation at her hospital, newest first
  (paginated), plus ``status``.
- ``POST /api/my-messages/`` ``{text, client_id?, language?}`` -- needs her
  open pregnancy (after discharge: 403 ``enrolment_required``, like her other
  monitoring features). 20 a day, 5 a minute (429).
- ``POST /api/my-messages/read/`` -- the team's messages marked read.

Hospital staff (admin: the whole hospital; provider/nurse/care manager: their
branches, plus women whose care team they are on or whose message task they
own; anyone else 403; another hospital's or another branch's patient 404):

- ``GET /api/care-messages/inbox/?status=open|overdue|urgent|handled&location=``
- ``GET|POST /api/patients/{id}/messages/`` -- the conversation; a reply.
- ``POST /api/patients/{id}/messages/handled/`` ``{note?}``.
"""

from __future__ import annotations

from django.db.models import Case, Count, IntegerField, Max, Min, Prefetch, Q, Value, When
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import user_role_code
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.assistant import screening
from momcare_platform.modules.pregnancy.assistant.api.views import EnrolmentRequired, is_enrolled
from momcare_platform.modules.pregnancy.assistant.services import crisis_help
from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask
from momcare_platform.modules.pregnancy.clinical_tasks.services import allowed_location
from momcare_platform.modules.pregnancy.messaging import services, texts, throttles
from momcare_platform.modules.pregnancy.messaging.api.serializers import (
    HandledSerializer,
    HerMessageSerializer,
    MessageSerializer,
    her_payload,
    staff_payload,
)
from momcare_platform.modules.pregnancy.messaging.models import MAX_TEXT, CareMessage
from momcare_platform.modules.pregnancy.shared import ENROLMENT_REQUIRED, PATIENT_NOT_FOUND, HerView, as_uuid

INBOX_STATUSES = ("open", "overdue", "urgent", "handled")


def _people():
    return User.objects.select_related("role").only("id", "first_name", "last_name", "email", "role__id", "role__code")


def _with_people(queryset):
    # NOT NULL author: prefetched, never joined (Phase 11).
    return queryset.prefetch_related(
        Prefetch("author", queryset=_people()), Prefetch("handled_by", queryset=_people())
    )


def _language(value, user, text: str = "") -> str:
    if value in texts.LANGUAGES:
        return value
    if text:
        return screening.detect_language(text)
    return user.language if getattr(user, "language", None) in texts.LANGUAGES else "en"


# ── Her app ──────────────────────────────────────────────────────────────────


class HerMessageBase(FeatureGatedView, HerView):
    feature_key = services.FEATURE

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not is_enrolled(request.user):
            raise EnrolmentRequired()

    def her_patient(self) -> Patient | None:
        org_id = self.request.user.organization_id
        return Patient.objects.filter(
            user=self.request.user, organization_id=org_id, location__organization_id=org_id
        ).first()


class MyMessagesView(HerMessageBase):
    """GET: ``{count, page, page_size, total_pages, next, previous, results:
    [message], status: {enabled, can_send, urgent_notice, reply_target_hours,
    messages_left_today, daily_limit, max_length, unread}}`` (newest first;
    ``?language=en|ur`` for the notice). POST: her message -> 201 ``{message,
    sync_status, show, notice, danger_signs, help}`` (200 for a replayed
    ``client_id``)."""

    def get(self, request):
        language = _language(request.query_params.get("language"), request.user)
        messages = self.her_rows(CareMessage.objects.all()).order_by("-created_at", "-id")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(_with_people(messages), request, view=self)
        response = paginator.get_paginated_response([her_payload(m) for m in page])
        response.data["status"] = {
            "enabled": True,
            "can_send": self.her_pregnancy() is not None,
            "urgent_notice": texts.pick(texts.URGENT_NOTICE, language),
            "reply_target_hours": services.REPLY_TARGET_HOURS,
            "messages_left_today": throttles.left_today(request, self),
            "daily_limit": throttles.daily_limit(),
            "max_length": MAX_TEXT,
            "unread": messages.filter(direction=CareMessage.FROM_TEAM, read_by_patient_at__isnull=True).count(),
        }
        return response

    def post(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = HerMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        client_id = data.get("client_id")
        replayed = services.find_replay(pregnancy.patient, client_id)
        if replayed is not None:
            message, created = replayed, False
        else:
            # Counted only now: a refused or invalid message never uses her day.
            wait = throttles.take(request, self)
            if wait is not None:
                self.throttled(request, wait)
            message, created = services.post_from_patient(
                pregnancy, by=request.user, text=data["text"], client_id=client_id
            )
        language = _language(data.get("language"), request.user, message.text)
        body = _her_post_body(message, language, request.user, pregnancy.patient.location.organization)
        body["sync_status"] = "created" if created else "duplicate"
        return Response(body, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


def _her_post_body(message: CareMessage, language: str, user, organization) -> dict:
    """What her app shows after sending: ``show`` is ``crisis``, ``danger_sign``
    or null; ``notice`` the text to show; ``danger_signs`` [{code, label,
    severity}] (catalogue rows); ``help`` (crisis only) ``{helplines,
    hospital}``, the assistant's own shape."""
    codes = list(message.danger_codes or [])
    show, help_, notice = None, None, texts.pick(texts.SENT, language)
    if message.urgent_reason == CareMessage.URGENT_SELF_HARM:
        show, help_, notice = "crisis", crisis_help(user, organization), texts.pick(texts.CRISIS, language)
    elif message.urgent_reason == CareMessage.URGENT_DANGER_SIGN:
        show = "danger_sign"
        notice = texts.pick(texts.DANGER_SIGN, language).format(advice=screening.advice(codes, language))
    message = _with_people(CareMessage.objects.filter(pk=message.pk)).get()
    return {
        "message": her_payload(message),
        "show": show,
        "notice": notice,
        "danger_signs": screening.sign_rows(codes, language),
        "help": help_,
    }


class MyMessagesReadView(HerMessageBase):
    """POST: her team's unread messages marked read -> ``{marked}``."""

    def post(self, request):
        patient = self.her_patient()
        if patient is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        return Response({"marked": services.mark_read(patient)})


# ── Staff ────────────────────────────────────────────────────────────────────


class IsHospitalStaffMember(BasePermission):
    """A hospital staff role with a hospital. No superuser bypass: platform,
    NGO, family and patient accounts are refused (403)."""

    def has_permission(self, request, view) -> bool:
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and user.organization_id is not None
            and user_role_code(user) in services.STAFF_ROLES
        )


class StaffMessageBase(FeatureGatedView, APIView):
    feature_key = services.FEATURE
    permission_classes = [IsAuthenticated, IsHospitalStaffMember]

    def patient(self, patient_id) -> Patient | None:
        pk = as_uuid(patient_id)
        if pk is None:
            return None
        return services.reachable_patients(self.request.user).filter(pk=pk).select_related("location").first()


def _patient_row(patient: Patient | None) -> dict | None:
    if patient is None:
        return None
    return {
        "id": str(patient.pk),
        "name": patient.full_name,
        "mrn": patient.mrn,
        "location": {"id": str(patient.location_id), "name": patient.location.name},
    }


def _thread_patient(patient: Patient) -> dict:
    """The thread's ``patient``: the inbox row plus her contact phone and
    whether she has the app -- both already on ``GET /api/patients/{id}/``
    for any staff member of her hospital, so nothing new is exposed."""
    row = _patient_row(patient) or {}
    row["phone"] = patient.phone or None
    row["has_app_account"] = patient.has_app_account
    return row


def _sign_labels(codes) -> list[dict]:
    """Catalogue labels only (``{code, label, severity}``), never her words."""
    return screening.sign_rows(list(codes or []), "en")


def _owner(task: ClinicalTask | None) -> dict | None:
    if task is None or task.assigned_to is None:
        return None
    user = task.assigned_to.user
    return {"staff_id": str(task.assigned_to_id), "name": user.get_full_name() or user.email}


class InboxView(StaffMessageBase):
    """One row per conversation: ``{patient: {id, name, mrn, location}, open_count,
    urgent_count, overdue_count, oldest_due_at, overdue, last_message_at,
    last_message: {id, text, created_at, urgent, urgent_reason, danger_signs},
    has_open_self_harm, open_danger_signs, owner: {staff_id, name} | null,
    task_id}``. ``danger_signs``/``open_danger_signs`` = catalogue rows
    ``{code, label, severity}``, never her words. Urgent first, then overdue, then the oldest due. ``handled``:
    conversations with nothing open, latest first."""

    def get(self, request):
        user = request.user
        wanted = request.query_params.get("status") or "open"
        if wanted not in INBOX_STATUSES:
            return Response(
                {"status": [f"Choose one of: {', '.join(INBOX_STATUSES)}."]}, status=status.HTTP_400_BAD_REQUEST
            )
        patients = services.reachable_patients(user)
        if request.query_params.get("location"):
            location = allowed_location(user, as_uuid(request.query_params["location"]))
            if location is None:
                return Response({"location": ["Not one of your branches."]}, status=status.HTTP_400_BAD_REQUEST)
            patients = patients.filter(location=location)
        now = timezone.now()
        open_q = Q(handled_at__isnull=True)
        rows = (
            services.her_messages(user.organization_id, patients.values("pk"))
            .filter(direction=CareMessage.FROM_PATIENT)
            .values("patient_id")
            .annotate(
                open_count=Count("pk", filter=open_q),
                urgent_count=Count("pk", filter=open_q & Q(urgent=True)),
                self_harm_count=Count("pk", filter=open_q & Q(urgent_reason=CareMessage.URGENT_SELF_HARM)),
                overdue_count=Count("pk", filter=open_q & Q(due_at__lt=now)),
                oldest_due_at=Min("due_at", filter=open_q),
                last_message_at=Max("created_at"),
            )
        )
        if wanted == "handled":
            rows = rows.filter(open_count=0).order_by("-last_message_at", "patient_id")
        else:
            rows = rows.filter(open_count__gt=0)
            if wanted == "overdue":
                rows = rows.filter(overdue_count__gt=0)
            elif wanted == "urgent":
                rows = rows.filter(urgent_count__gt=0)
            rows = rows.annotate(
                urgent_rank=Case(
                    When(urgent_count__gt=0, then=Value(0)), default=Value(1), output_field=IntegerField()
                ),
                overdue_rank=Case(
                    When(overdue_count__gt=0, then=Value(0)), default=Value(1), output_field=IntegerField()
                ),
            ).order_by("urgent_rank", "overdue_rank", "oldest_due_at", "patient_id")
        paginator = DefaultPagination()
        page = list(paginator.paginate_queryset(rows, request, view=self))
        ids = [row["patient_id"] for row in page]
        people = {p.pk: p for p in Patient.objects.filter(pk__in=ids).select_related("location")}
        latest = {
            m.patient_id: m
            for m in CareMessage.objects.filter(
                organization_id=user.organization_id, patient_id__in=ids, direction=CareMessage.FROM_PATIENT
            )
            .order_by("patient_id", "-created_at")
            .distinct("patient_id")
        }
        # One query for the page: every open urgent message's sign codes.
        open_codes: dict = {}
        for patient_id, codes in CareMessage.objects.filter(
            organization_id=user.organization_id,
            patient_id__in=ids,
            direction=CareMessage.FROM_PATIENT,
            handled_at__isnull=True,
            urgent=True,
        ).values_list("patient_id", "danger_codes"):
            bucket = open_codes.setdefault(patient_id, [])
            bucket.extend(code for code in codes or [] if code not in bucket)
        tasks = {
            t.patient_id: t
            for t in ClinicalTask.objects.filter(
                organization_id=user.organization_id,
                patient_id__in=ids,
                source=ClinicalTask.SOURCE_MESSAGE,
                status=ClinicalTask.STATUS_OPEN,
            ).select_related("assigned_to__user")
        }
        results = []
        for row in page:
            message = latest.get(row["patient_id"])
            task = tasks.get(row["patient_id"])
            results.append(
                {
                    "patient": _patient_row(people.get(row["patient_id"])),
                    "open_count": row["open_count"],
                    "urgent_count": row["urgent_count"],
                    "overdue_count": row["overdue_count"],
                    "oldest_due_at": row["oldest_due_at"],
                    "overdue": row["overdue_count"] > 0,
                    "last_message_at": row["last_message_at"],
                    "last_message": {
                        "id": str(message.pk),
                        "text": message.text[:140],
                        "created_at": message.created_at,
                        "urgent": message.urgent,
                        "urgent_reason": message.urgent_reason or None,
                        "danger_signs": _sign_labels(message.danger_codes),
                    }
                    if message is not None
                    else None,
                    "has_open_self_harm": row["self_harm_count"] > 0,
                    "open_danger_signs": _sign_labels(open_codes.get(row["patient_id"])),
                    "owner": _owner(task),
                    "task_id": str(task.pk) if task is not None else None,
                }
            )
        return paginator.get_paginated_response(results)


class PatientMessagesView(StaffMessageBase):
    """GET: her conversation (newest first, paginated, staff payload) plus
    ``patient`` (+ ``phone``, ``has_app_account``), ``open_count``, ``owner``, ``task_id``. POST ``{text}``: a reply
    -> 201 ``{message, handled}`` (``handled``: how many of her messages it
    answered)."""

    def get(self, request, patient_id):
        patient = self.patient(patient_id)
        if patient is None:
            return Response(PATIENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        messages = services.her_messages(request.user.organization_id, [patient.pk]).order_by("-created_at", "-id")
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(_with_people(messages), request, view=self)
        now = timezone.now()
        response = paginator.get_paginated_response([staff_payload(m, now=now) for m in page])
        task = (
            ClinicalTask.objects.filter(
                organization_id=request.user.organization_id,
                patient=patient,
                source=ClinicalTask.SOURCE_MESSAGE,
                status=ClinicalTask.STATUS_OPEN,
            )
            .select_related("assigned_to__user")
            .first()
        )
        response.data["patient"] = _thread_patient(patient)
        response.data["open_count"] = messages.filter(
            direction=CareMessage.FROM_PATIENT, handled_at__isnull=True
        ).count()
        response.data["owner"] = _owner(task)
        response.data["task_id"] = str(task.pk) if task is not None else None
        return response

    def post(self, request, patient_id):
        patient = self.patient(patient_id)
        if patient is None:
            return Response(PATIENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = MessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        message, handled = services.reply(patient, by=request.user, text=serializer.validated_data["text"])
        message = _with_people(CareMessage.objects.filter(pk=message.pk)).get()
        return Response({"message": staff_payload(message), "handled": handled}, status=status.HTTP_201_CREATED)


class PatientMessagesHandledView(StaffMessageBase):
    """POST ``{note?}``: her open messages handled without a reply ->
    ``{handled}``; 409 ``nothing_open`` when none waits."""

    def post(self, request, patient_id):
        patient = self.patient(patient_id)
        if patient is None:
            return Response(PATIENT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = HandledSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            handled = services.mark_handled(patient, by=request.user, note=serializer.validated_data.get("note", ""))
        except services.MessagingError as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=exc.status)
        return Response({"handled": handled})
