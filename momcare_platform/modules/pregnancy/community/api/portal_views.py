"""The NGO portal's community screens (Phase 21, design N1/N2): the community
register, home visits, visit checklists and referrals.

``IsNgoMember`` (admin or coordinator; never a field worker), scoped to the
caller's NGO before any lookup (``NgoScopedQuerysetMixin``: another NGO's id is
a 404), with ``app.current_ngo_id`` as the database's own layer. Checklists are
the admin's to write; coordinators read them. Every payload is built field by
field and holds only what the NGO's own people collected -- never a hospital
row.
"""

from __future__ import annotations

from django.db.models import Max, Prefetch, Q
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common import sync
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import NGO_TENANT_ROLE_CODES, IsNgoAdmin, IsNgoMember
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.community import referrals, services
from momcare_platform.modules.pregnancy.community.api.field_views import error_response
from momcare_platform.modules.pregnancy.community.api.serializers import (
    AssignSerializer,
    CancelSerializer,
    ChecklistSerializer,
    ChecklistUpdateSerializer,
    ConsentChangeSerializer,
    MemberUpdateSerializer,
)
from momcare_platform.modules.pregnancy.community.models import (
    VIA_NGO_PORTAL,
    CommunityMember,
    CommunityReferral,
    HomeVisit,
    ScreeningResult,
    VisitChecklist,
)
from momcare_platform.modules.pregnancy.community.sync import send_from_input

MEMBER_NOT_FOUND = {"detail": "Community member not found."}
VISIT_NOT_FOUND = {"detail": "Home visit not found."}
CHECKLIST_NOT_FOUND = {"detail": "Checklist not found."}
REFERRAL_NOT_FOUND = {"detail": "Referral not found."}


def _uuid(value):
    return sync.parse_client_id(value)


class CommunityPortalView(NgoScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsNgoMember]

    def paginate(self, queryset, build):
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, self.request, view=self)
        return paginator.get_paginated_response([build(row) for row in page])

    def members(self):
        return self.scope_to_ngo(CommunityMember.objects.select_related("admin1", "admin2", "assigned_worker"))

    def get_member(self, member_id):
        pk = _uuid(member_id)
        return self.members().filter(pk=pk).first() if pk else None


# ── The community register ──────────────────────────────────────────────────


class CommunityMemberListView(CommunityPortalView):
    """``GET /api/ngo/community-members/`` -- ``?search=`` (name, phone,
    village), ``?assigned_worker=me|unassigned|<id>``, ``?status=``,
    ``?admin2=<district id>``. Women are registered from the field app (with
    her consent); the portal edits, assigns and records consent changes."""

    def get(self, request):
        params = request.query_params
        queryset = self.members().annotate(last_visit=Max("visits__visited_at"))
        search = (params.get("search") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(name__icontains=search) | Q(phone__icontains=search) | Q(village__icontains=search)
            )
        worker = params.get("assigned_worker")
        if worker == "me":
            queryset = queryset.filter(assigned_worker=request.user)
        elif worker == "unassigned":
            queryset = queryset.filter(assigned_worker__isnull=True)
        elif worker:
            queryset = queryset.filter(assigned_worker_id=_uuid(worker)) if _uuid(worker) else queryset.none()
        if params.get("status") in dict(CommunityMember.STATUS_CHOICES):
            queryset = queryset.filter(status=params["status"])
        # ASCII digits only: "²" passes isdigit() and int() raised (500).
        if (params.get("admin2") or "").isascii() and (params.get("admin2") or "").isdigit():
            queryset = queryset.filter(admin2_id=int(params["admin2"]))
        return self.paginate(
            queryset.order_by("name", "created_at", "id"),
            lambda m: services.member_payload(m, last_visit_at=m.last_visit),
        )


class CommunityMemberDetailView(CommunityPortalView):
    """``GET`` -- her record, consent states, latest visits and referrals.
    ``PATCH`` (admin or coordinator) -- an edit names the copy it was made on
    (``base_updated_at``); a stale one is 409 ``conflict`` with the server's
    copy (design X7)."""

    def get(self, request, member_id):
        member = self.get_member(member_id)
        if member is None:
            return Response(MEMBER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(self.detail(member))

    def detail(self, member: CommunityMember) -> dict:
        visits = (
            HomeVisit.objects.filter(member=member)
            .select_related("worker", "checklist")
            .prefetch_related(Prefetch("screenings", queryset=ScreeningResult.objects.order_by("created_at")))
            .order_by("-visited_at")[:10]
        )
        last = HomeVisit.objects.filter(member=member).aggregate(last=Max("visited_at"))["last"]
        return {
            **services.member_payload(member, last_visit_at=last),
            "consents": services.consent_states(member),
            "visits": [services.visit_payload(v, screenings=v.screenings.all()) for v in visits],
            "referrals": [
                referrals.ngo_payload(r, member=member)
                for r in CommunityReferral.objects.filter(member=member).order_by("-sent_at")
            ],
        }

    def patch(self, request, member_id):
        member = self.get_member(member_id)
        if member is None:
            return Response(MEMBER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = MemberUpdateSerializer(
            data=request.data, partial=True, context={"default_country": request.user.ngo.country_code}
        )
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        base = data.pop("base_updated_at", None)
        if base is None:
            return Response(
                {"base_updated_at": ["Send the updated_at of the copy you edited."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            member, _applied = services.update_member(member, data=data, by=request.user, base_updated_at=base)
        except services.StaleEdit:
            return Response(
                {
                    "detail": "Someone changed this record since you opened it.",
                    "code": "conflict",
                    "server": services.member_payload(self.get_member(member.pk)),
                },
                status=status.HTTP_409_CONFLICT,
            )
        except services.CommunityError as exc:
            return error_response(exc)
        return Response(self.detail(self.get_member(member.pk)))


class CommunityMemberAssignView(CommunityPortalView):
    """``POST /api/ngo/community-members/{id}/assign/ {worker: <id>|null}`` --
    one of this NGO's active people (a field worker usually)."""

    def post(self, request, member_id):
        member = self.get_member(member_id)
        if member is None:
            return Response(MEMBER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = AssignSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        worker = None
        if serializer.validated_data["worker"] is not None:
            worker = (
                self.scope_to_ngo(User.objects.filter(is_active=True, role__code__in=NGO_TENANT_ROLE_CODES))
                .filter(pk=serializer.validated_data["worker"])
                .first()
            )
            if worker is None:
                return Response({"worker": ["Choose an active member of your NGO."]}, status=400)
        if member.is_deidentified:
            return Response(
                {"detail": "Her details were removed when she withdrew consent.", "code": "member_deidentified"},
                status=status.HTTP_409_CONFLICT,
            )
        services.assign_member(member, worker)
        return Response(services.member_payload(self.get_member(member.pk)))


class CommunityMemberConsentView(CommunityPortalView):
    """``POST /api/ngo/community-members/{id}/consent/ {purpose, status,
    method, text_version, recorded_at?}`` -- a change she gave by phone or in
    person to a coordinator. Withdrawing ``community_outreach`` de-identifies
    her at once."""

    def post(self, request, member_id):
        member = self.get_member(member_id)
        if member is None:
            return Response(MEMBER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ConsentChangeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            services.record_consent(
                member,
                purpose=data["purpose"],
                status=data["status"],
                text_version=data["text_version"],
                method=data["method"],
                by=request.user,
                via=VIA_NGO_PORTAL,
                recorded_at=data.get("recorded_at"),
            )
        except services.CommunityError as exc:
            return error_response(exc)
        member.refresh_from_db()
        return Response({**services.member_payload(member), "consents": services.consent_states(member)})


# ── Home visits ─────────────────────────────────────────────────────────────


class HomeVisitBase(CommunityPortalView):
    def visits(self):
        return (
            self.scope_to_ngo(HomeVisit.objects.select_related("worker", "checklist"))
            .prefetch_related(Prefetch("screenings", queryset=ScreeningResult.objects.order_by("created_at")))
            .prefetch_related("referrals")
        )

    @staticmethod
    def payload(visit: HomeVisit) -> dict:
        return services.visit_payload(
            visit, screenings=visit.screenings.all(), referral_ids=[r.pk for r in visit.referrals.all()]
        )


class HomeVisitListView(HomeVisitBase):
    """``GET /api/ngo/home-visits/`` -- newest first; ``?member=``,
    ``?worker=``, ``?from=&to=`` (YYYY-MM-DD), ``?danger_signs=true``,
    ``?far_from_home=true``."""

    def get(self, request):
        params = request.query_params
        queryset = self.visits().order_by("-visited_at", "-id")
        if params.get("member"):
            queryset = (
                queryset.filter(member_id=_uuid(params["member"])) if _uuid(params["member"]) else queryset.none()
            )
        if params.get("worker"):
            queryset = (
                queryset.filter(worker_id=_uuid(params["worker"])) if _uuid(params["worker"]) else queryset.none()
            )
        days = {}
        for name, lookup in (("from", "visited_at__date__gte"), ("to", "visited_at__date__lte")):
            if params.get(name):
                try:
                    # Django 6 raises on a well-formed impossible date (2026-02-30): a 500.
                    day = parse_date(params[name])
                except ValueError:
                    day = None
                if day is None or not 1900 <= day.year <= 2100:
                    return Response({name: ["Enter a date as YYYY-MM-DD."]}, status=status.HTTP_400_BAD_REQUEST)
                days[name] = day
                queryset = queryset.filter(**{lookup: day})
        if "from" in days and "to" in days and days["from"] > days["to"]:
            return Response({"to": ["Must be on or after from."]}, status=status.HTTP_400_BAD_REQUEST)
        if params.get("danger_signs") == "true":
            queryset = queryset.exclude(danger_severity="none")
        if params.get("far_from_home") == "true":
            queryset = queryset.filter(far_from_home=True)
        return self.paginate(queryset, self.payload)


class HomeVisitDetailView(HomeVisitBase):
    def get(self, request, visit_id):
        pk = _uuid(visit_id)
        visit = self.visits().filter(pk=pk).first() if pk else None
        if visit is None:
            return Response(VISIT_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(self.payload(visit))


# ── Visit checklists ────────────────────────────────────────────────────────


class ChecklistBase(CommunityPortalView):
    def get_permissions(self):
        if self.request.method in ("POST", "PATCH"):
            return [IsAuthenticated(), IsNgoAdmin()]
        return super().get_permissions()

    def get_checklist(self, checklist_id):
        pk = _uuid(checklist_id)
        return self.scope_to_ngo(VisitChecklist.objects.all()).filter(pk=pk).first() if pk else None


class ChecklistListView(ChecklistBase):
    """``GET /api/ngo/visit-checklists/`` (``?status=``); ``POST`` (NGO admin)
    ``{name, description?, phase?, items}`` -- a draft (v1, or the next
    version of an existing name). Items: ``{code, label, label_ur?, type:
    yes_no|choice|number|text, choices?, min?, max?, unit?, required?,
    source?}``. No checklist is seeded: its questions are the NGO's own."""

    def get(self, request):
        queryset = self.scope_to_ngo(VisitChecklist.objects.all()).order_by("name", "-version")
        if request.query_params.get("status") in dict(VisitChecklist.STATUS_CHOICES):
            queryset = queryset.filter(status=request.query_params["status"])
        return self.paginate(queryset, services.checklist_payload)

    def post(self, request):
        serializer = ChecklistSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            checklist = services.create_checklist(request.user.ngo, by=request.user, **data)
        except services.CommunityError as exc:
            return error_response(exc)
        return Response(services.checklist_payload(checklist), status=status.HTTP_201_CREATED)


class ChecklistDetailView(ChecklistBase):
    """``GET``; ``PATCH`` (NGO admin) a draft only -- a published version is
    frozen (visits name it), so a change is a new version."""

    def get(self, request, checklist_id):
        checklist = self.get_checklist(checklist_id)
        if checklist is None:
            return Response(CHECKLIST_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(services.checklist_payload(checklist))

    def patch(self, request, checklist_id):
        checklist = self.get_checklist(checklist_id)
        if checklist is None:
            return Response(CHECKLIST_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ChecklistUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        try:
            services.update_checklist(checklist, serializer.validated_data)
        except services.CommunityError as exc:
            return error_response(exc)
        return Response(services.checklist_payload(checklist))


class ChecklistActionView(ChecklistBase):
    """``POST /api/ngo/visit-checklists/{id}/publish|retire/`` (NGO admin).
    Publishing retires the name's previous published version."""

    checklist_action = ""
    permission_classes = [IsAuthenticated, IsNgoAdmin]

    def post(self, request, checklist_id):
        checklist = self.get_checklist(checklist_id)
        if checklist is None:
            return Response(CHECKLIST_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            if self.checklist_action == "publish":
                services.publish_checklist(checklist)
            else:
                services.retire_checklist(checklist)
        except services.CommunityError as exc:
            return error_response(exc)
        return Response(services.checklist_payload(checklist))


# ── Referrals (the NGO's side) ──────────────────────────────────────────────


class NgoReferralBase(CommunityPortalView):
    def referrals(self):
        return self.scope_to_ngo(CommunityReferral.objects.select_related("member"))

    def get_referral(self, referral_id):
        pk = _uuid(referral_id)
        return self.referrals().filter(pk=pk).first() if pk else None


class NgoReferralListView(NgoReferralBase):
    """``GET /api/ngo/referrals/`` -- ``?status=``, ``?urgency=``,
    ``?member=``. ``POST`` (admin or coordinator) ``{member, to_organization,
    to_location?, urgency?, danger_signs?, phase?, screening?, note?, consent:
    {acknowledged: true, method, text_version, acknowledged_at?}}`` -- needs
    her acknowledgement for this referral; the hospital must accept community
    referrals (``GET /api/ngo/hospitals/?purpose=referral``)."""

    def get(self, request):
        params = request.query_params
        queryset = self.referrals().order_by("-sent_at", "-id")
        if params.get("status") in dict(CommunityReferral.STATUS_CHOICES):
            queryset = queryset.filter(status=params["status"])
        if params.get("urgency") in ("emergency", "urgent", "routine"):
            queryset = queryset.filter(urgency=params["urgency"])
        if params.get("member"):
            queryset = (
                queryset.filter(member_id=_uuid(params["member"])) if _uuid(params["member"]) else queryset.none()
            )
        return self.paginate(queryset, referrals.ngo_payload)

    def post(self, request):
        member = self.get_member(request.data.get("member"))
        if member is None:
            return Response(MEMBER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            referral, _created = send_from_input(request.user.ngo, member, dict(request.data), by=request.user)
        except services.CommunityError as exc:
            return error_response(exc)
        return Response(referrals.ngo_payload(referral, detail=True), status=status.HTTP_201_CREATED)


class NgoReferralDetailView(NgoReferralBase):
    def get(self, request, referral_id):
        referral = self.get_referral(referral_id)
        if referral is None:
            return Response(REFERRAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(referrals.ngo_payload(referral, detail=True))


class NgoReferralCancelView(NgoReferralBase):
    """``POST /api/ngo/referrals/{id}/cancel/ {reason}`` -- only while the
    hospital has not acted on it (sent or received)."""

    def post(self, request, referral_id):
        referral = self.get_referral(referral_id)
        if referral is None:
            return Response(REFERRAL_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = CancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            referral = referrals.cancel(referral, by=request.user, reason=serializer.validated_data["reason"])
        except services.CommunityError as exc:
            return error_response(exc)
        return Response(referrals.ngo_payload(self.get_referral(referral.pk), detail=True))
