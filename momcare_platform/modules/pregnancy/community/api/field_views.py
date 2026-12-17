"""The NGO field app's endpoints (Phase 21, design N1), under ``/api/ngo/field/``.

**Who.** ``IsNgoFieldStaff``: a field worker, coordinator or admin of a verified
NGO. The field worker reaches **only** these (and her app-only account's own
auth): ``IsNgoMember`` keeps every NGO portal endpoint to the portal's two
roles, so the portal's admin screens stay closed to it (tested over every
portal route).

**Tenancy.** ``NgoScopedQuerysetMixin``: scoped to the caller's NGO before any
lookup (another NGO's id is a 404), with ``app.current_ngo_id`` set from the
token as the second, independent layer. A field worker works their own women
(assigned to them or registered by them); a coordinator or admin any of the
NGO's. Nothing here reads a hospital table, except the list of hospitals that
accept referrals (id, name, city, branch names -- read under the bypass).
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Max, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_model import safety_net
from momcare_platform.core.common import sync
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsNgoFieldStaff
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin
from momcare_platform.modules.pregnancy.bands.api.serializers import TASK_RELATED
from momcare_platform.modules.pregnancy.community import referrals, services
from momcare_platform.modules.pregnancy.community.api.serializers import FieldSyncSerializer
from momcare_platform.modules.pregnancy.community.models import (
    CommunityMember,
    CommunityReferral,
    VisitChecklist,
)
from momcare_platform.modules.pregnancy.community.sync import FieldSync
from momcare_platform.modules.pregnancy.symptoms import catalogue

MEMBER_NOT_FOUND = {"detail": "Community member not found."}
REFERRAL_NOT_FOUND = {"detail": "Referral not found."}


def error_response(exc: services.CommunityError) -> Response:
    body: dict = {"detail": str(exc), "code": exc.code}
    if exc.field:
        body[exc.field] = [str(exc)]
    return Response(body, status=exc.status)


def _version(payload) -> str:
    """A short content hash, so the app knows when to refresh a catalogue."""
    raw = json.dumps(payload, sort_keys=True, cls=DjangoJSONEncoder).encode()
    return hashlib.sha256(raw).hexdigest()[:12]


# A row's updated_at is stamped when it is saved, but it becomes visible only
# when its request commits (a 100-item batch can take seconds). Answering "now"
# let a changes call taken in that gap skip the row for good (a de-identified
# woman's name stayed on the worker's phone). The next since starts this far
# back; the app gets a few rows twice, full copies it replaces by id.
SYNC_OVERLAP = timedelta(minutes=2)


def sync_point():
    return timezone.now() - SYNC_OVERLAP


class FieldView(NgoScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsNgoFieldStaff]

    def my_members(self):
        """The women this person works in the field: assigned to them or
        registered by them (whatever their role -- the app's list)."""
        user = self.request.user
        return self.scope_to_ngo(CommunityMember.objects.all()).filter(Q(assigned_worker=user) | Q(created_by=user))

    def workable_members(self):
        return services.members_for(self.request.user, self.scope_to_ngo(CommunityMember.objects.all()))

    def member_rows(self, queryset) -> list[dict]:
        queryset = queryset.select_related("admin1", "admin2", "assigned_worker").annotate(
            last_visit=Max("visits__visited_at")
        )
        consents: dict = {}
        from momcare_platform.modules.pregnancy.community.models import CommunityConsent  # noqa: PLC0415

        rows = list(queryset.order_by("name", "created_at"))
        for consent in CommunityConsent.objects.filter(member__in=[m.pk for m in rows]):
            consents.setdefault(consent.member_id, {})[consent.purpose] = consent.status
        return [
            {
                **services.member_payload(m, last_visit_at=m.last_visit),
                "consents": {p: consents.get(m.pk, {}).get(p, "not_asked") for p in services.PURPOSES},
            }
            for m in rows
        ]

    def my_referrals(self):
        user = self.request.user
        return self.scope_to_ngo(CommunityReferral.objects.all()).filter(
            Q(sent_by=user) | Q(member__assigned_worker=user)
        )

    def my_tasks(self):
        from momcare_platform.modules.pregnancy.bands.api.serializers import task_payload  # noqa: PLC0415
        from momcare_platform.modules.pregnancy.bands.models import NgoTask  # noqa: PLC0415

        return task_payload, self.scope_to_ngo(NgoTask.objects.all()).filter(assigned_to=self.request.user)

    def open_surveys(self):
        from momcare_platform.modules.pregnancy.outreach.models import Survey  # noqa: PLC0415

        return self.scope_to_ngo(Survey.objects.select_related("programme")).filter(status=Survey.STATUS_OPEN)


def _danger_signs() -> dict:
    return {phase: catalogue.catalogue_payload(phase)["signs"] for phase in catalogue.PHASES}


class FieldBootstrapView(FieldView):
    """``GET /api/ngo/field/bootstrap/`` -- everything the app needs offline:
    the caller and their NGO, their women (with consent states and last
    visit), the published checklists, the danger-sign lists and the field
    advice, the safety net's platform table (to level a screening offline),
    the consent wording versions, their open tasks, the open surveys, the
    hospitals that accept referrals, and the server's clock (``since`` for
    ``changes``)."""

    def get(self, request):
        user = request.user
        ngo = user.ngo
        signs = _danger_signs()
        thresholds = safety_net.reference_table()
        task_payload, tasks = self.my_tasks()
        from momcare_platform.modules.pregnancy.bands.models import NgoTask  # noqa: PLC0415
        from momcare_platform.modules.pregnancy.outreach import surveys  # noqa: PLC0415

        return Response(
            {
                "server_time": sync_point(),
                "me": {
                    "id": str(user.pk),
                    "name": user.full_name or user.email,
                    "role": user.role_code,
                    "ngo": {"id": str(ngo.pk), "name": ngo.name, "badge": ngo.badge},
                },
                "members": self.member_rows(self.my_members()),
                "checklists": [
                    services.checklist_payload(c)
                    for c in self.scope_to_ngo(VisitChecklist.objects.filter(status=VisitChecklist.STATUS_PUBLISHED))
                ],
                "danger_signs": signs,
                "advice": services.FIELD_ADVICE,
                "advice_source": services.FIELD_ADVICE_SOURCE,
                "safety_thresholds": thresholds,
                "screening_rules": services.SCREENING_SOURCE,
                "versions": {"danger_signs": _version(signs), "safety_thresholds": _version(thresholds)},
                "consent_text_versions": {
                    purpose: versions[-1]
                    for purpose, versions in settings.MOMCARE_COMMUNITY_CONSENT_TEXT_VERSIONS.items()
                },
                "tasks": [
                    task_payload(t)
                    for t in tasks.filter(status__in=NgoTask.OPEN_STATUSES).select_related(*TASK_RELATED)
                ],
                "surveys": [surveys.survey_payload(s) for s in self.open_surveys()],
                "hospitals": referrals.accepting_hospitals(limit=100),
                "limits": {
                    "max_items_per_batch": sync.MAX_ITEMS,
                    "max_body_bytes": sync.MAX_BODY_BYTES,
                    "client_time_past_days": sync.CLIENT_TIME_PAST.days,
                    "far_from_home_metres": services.FAR_FROM_HOME_METRES,
                },
            }
        )


class FieldSyncView(FieldView):
    """``POST /api/ngo/field/sync/`` ``{items: [...]}`` (≤ 100, ≤ 1 MB, gzip
    accepted) -- see ``community/sync.py``. Answers 200 with every item's
    ``created | duplicate | rejected | conflict`` and the counts; a body that
    is not a batch at all is a 400 (413 / 415 for size and encoding)."""

    @extend_schema(request=FieldSyncSerializer)
    def post(self, request):
        items, error = sync.read_batch(request)
        if error is not None:
            return error
        return Response({**FieldSync(request.user).run(items), "server_time": sync_point()})


class FieldChangesView(FieldView):
    """``GET /api/ngo/field/changes/?since=<server_time>`` -- what changed on
    the server since the app last synced: its women (an edit in the portal, a
    reassignment, a withdrawal), checklists, its referrals' statuses, its tasks
    and the surveys. ``server_time`` is the next ``since``."""

    def get(self, request):
        raw = request.query_params.get("since") or ""
        try:
            since = parse_datetime(raw.replace(" ", "+"))
        except ValueError:  # well formed but impossible (2026-02-30): was a 500
            since = None
        if since is None or timezone.is_naive(since):
            return Response(
                {"since": ["Send the server_time of your last bootstrap or changes call (ISO 8601 with zone)."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        now = sync_point()
        task_payload, tasks = self.my_tasks()
        from momcare_platform.modules.pregnancy.outreach import surveys  # noqa: PLC0415
        from momcare_platform.modules.pregnancy.outreach.models import Survey  # noqa: PLC0415

        return Response(
            {
                "server_time": now,
                "since": since,
                "members": self.member_rows(self.my_members().filter(updated_at__gt=since)),
                # Changed and no longer this person's (reassigned away): the
                # app drops any of these it holds. Ids only.
                "members_removed": [
                    str(pk)
                    for pk in self.scope_to_ngo(CommunityMember.objects.filter(updated_at__gt=since))
                    .exclude(Q(assigned_worker=request.user) | Q(created_by=request.user))
                    .values_list("pk", flat=True)
                ],
                "checklists": [
                    services.checklist_payload(c)
                    for c in self.scope_to_ngo(VisitChecklist.objects.filter(updated_at__gt=since)).exclude(
                        status=VisitChecklist.STATUS_DRAFT
                    )
                ],
                "referrals": [
                    referrals.ngo_payload(r)
                    for r in self.my_referrals().filter(updated_at__gt=since).select_related("member")
                ],
                # Changed and no longer this person's (she was reassigned, then
                # perhaps withdrew): the app drops them -- a referral carries her
                # name (review batch 58, as tasks in batch 45). Ids only.
                "referrals_removed": [
                    str(pk)
                    for pk in self.scope_to_ngo(CommunityReferral.objects.filter(updated_at__gt=since))
                    .exclude(Q(sent_by=request.user) | Q(member__assigned_worker=request.user))
                    .values_list("pk", flat=True)
                ],
                "tasks": [task_payload(t) for t in tasks.filter(updated_at__gt=since).select_related(*TASK_RELATED)],
                # Changed and no longer this person's (reassigned, unassigned):
                # the app drops them -- a task moved away stayed on the phone
                # with her name, even after a withdrawal (review batch 45).
                "tasks_removed": [
                    str(pk)
                    for pk in self.scope_to_ngo(tasks.model.objects.filter(updated_at__gt=since))
                    .exclude(assigned_to=request.user)
                    .values_list("pk", flat=True)
                ],
                "surveys": [
                    surveys.survey_payload(s)
                    for s in self.scope_to_ngo(Survey.objects.select_related("programme"))
                    .filter(updated_at__gt=since)
                    .exclude(status=Survey.STATUS_DRAFT)
                ],
            }
        )


class FieldMemberLinkCodeView(FieldView):
    """``POST /api/ngo/field/members/{id}/link-code/`` -- a six-digit code to
    show her, valid ``MOMCARE_COMMUNITY_LINK_CODE_MINUTES`` and once: she
    enters it in her app (``POST /api/my-community/link/``) to link her app to
    this record. Only its HMAC is stored."""

    def post(self, request, member_id):
        member = self.workable_members().filter(pk=_uuid(member_id)).first() if _uuid(member_id) else None
        if member is None:
            return Response(MEMBER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            code, expires_at = services.issue_link_code(member)
        except services.CommunityError as exc:
            return error_response(exc)
        return Response(
            {
                "code": code,
                "expires_at": expires_at,
                "instructions": "Ask her to open MomCare, choose 'Link my NGO record' and enter this code.",
            }
        )


class FieldReferralListView(FieldView):
    """``GET /api/ngo/field/referrals/`` -- the referrals this person sent or
    that concern their women, newest first; ``?status=``. Sending is a sync
    item (``referral``, or a visit whose outcome is ``referral``)."""

    def get(self, request):
        queryset = self.my_referrals().select_related("member").order_by("-sent_at", "-id")
        if request.query_params.get("status") in dict(CommunityReferral.STATUS_CHOICES):
            queryset = queryset.filter(status=request.query_params["status"])
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([referrals.ngo_payload(r) for r in page])


class FieldReferralDetailView(FieldView):
    def get(self, request, referral_id):
        pk = _uuid(referral_id)
        referral = self.my_referrals().select_related("member").filter(pk=pk).first() if pk else None
        if referral is None:
            return Response(REFERRAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(referrals.ngo_payload(referral, detail=True))


class FieldHospitalListView(FieldView):
    """``GET /api/ngo/field/hospitals/?search=`` -- hospitals that accept
    community referrals (approved, with ``community_referrals`` on): id, name,
    city and branch names, nothing else."""

    def get(self, request):
        rows = referrals.accepting_hospitals((request.query_params.get("search") or "").strip())
        return Response({"count": len(rows), "results": rows})


def _uuid(value):
    return sync.parse_client_id(value)
