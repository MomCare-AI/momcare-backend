"""Feedback surveys (Phase 21, design N8).

NGO portal: ``NgoScopedQuerysetMixin`` (scope first; another NGO's survey is a
404). The NGO admin builds, opens and closes; coordinators read the list and
the results (without free text). Her app: open surveys of the NGOs whose record
of her she linked, read under the bypass and filtered on her account.
"""

from __future__ import annotations

from django.db import transaction
from django.db.models import Count
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common import sync
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.permissions import IsNgoAdmin, IsNgoMember, IsPatient
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.scoping import NgoScopedQuerysetMixin
from momcare_platform.modules.pregnancy.outreach import surveys
from momcare_platform.modules.pregnancy.outreach.models import Survey, SurveyResponse

NOT_FOUND = {"detail": "Survey not found."}


class SurveyInputSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=150)
    description = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")
    questions = serializers.ListField(child=serializers.DictField(), allow_empty=False)
    audience = serializers.ChoiceField(choices=Survey.AUDIENCE_CHOICES, required=False, default="all_members")
    programme = serializers.UUIDField(required=False, allow_null=True)


class SurveyAnswerSerializer(serializers.Serializer):
    client_id = serializers.UUIDField()
    answers = serializers.DictField()


def _error(exc: surveys.SurveyError) -> Response:
    body: dict = {"detail": str(exc), "code": exc.code}
    if exc.field:
        body[exc.field] = [str(exc)]
    return Response(body, status=exc.status)


class SurveyView(NgoScopedQuerysetMixin, APIView):
    permission_classes = [IsAuthenticated, IsNgoMember]

    def get_permissions(self):
        if self.request.method in ("POST", "PATCH"):
            return [IsAuthenticated(), IsNgoAdmin()]
        return super().get_permissions()

    def surveys(self):
        return self.scope_to_ngo(Survey.objects.select_related("programme"))

    def get_survey(self, survey_id):
        pk = sync.parse_client_id(survey_id)
        return self.surveys().filter(pk=pk).first() if pk else None


class SurveyListView(SurveyView):
    """``GET /api/ngo/surveys/`` (``?status=``); ``POST`` (NGO admin) ``{title,
    description?, questions, audience?, programme?}`` -- a draft. Questions:
    ``{code, text, text_ur?, type: rating|yes_no|choice|text, choices?,
    required?}``."""

    def get(self, request):
        queryset = self.surveys().annotate(n=Count("responses")).order_by("-created_at", "-id")
        if request.query_params.get("status") in dict(Survey.STATUS_CHOICES):
            queryset = queryset.filter(status=request.query_params["status"])
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([surveys.survey_payload(s, response_count=s.n) for s in page])

    def post(self, request):
        serializer = SurveyInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            survey = surveys.create_survey(
                request.user.ngo,
                title=data["title"],
                description=data["description"],
                questions=data["questions"],
                audience=data["audience"],
                programme_id=data.get("programme"),
                by=request.user,
            )
        except surveys.SurveyError as exc:
            return _error(exc)
        return Response(surveys.survey_payload(survey, response_count=0), status=status.HTTP_201_CREATED)


class SurveyDetailView(SurveyView):
    """``GET``; ``PATCH`` (NGO admin) a draft only -- questions freeze when the
    survey opens."""

    def get(self, request, survey_id):
        survey = self.get_survey(survey_id)
        if survey is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(surveys.survey_payload(survey, response_count=survey.responses.count()))

    def patch(self, request, survey_id):
        survey = self.get_survey(survey_id)
        if survey is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = SurveyInputSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        try:
            survey = surveys.update_survey(survey, dict(serializer.validated_data))
        except surveys.SurveyError as exc:
            return _error(exc)
        return Response(surveys.survey_payload(survey, response_count=0))


class SurveyActionView(SurveyView):
    """``POST /api/ngo/surveys/{id}/open|close/`` (NGO admin)."""

    survey_action = ""
    permission_classes = [IsAuthenticated, IsNgoAdmin]

    def post(self, request, survey_id):
        survey = self.get_survey(survey_id)
        if survey is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            if self.survey_action == "open":
                survey = surveys.open_survey(survey)
            else:
                survey = surveys.close_survey(survey)
        except surveys.SurveyError as exc:
            return _error(exc)
        return Response(surveys.survey_payload(survey, response_count=survey.responses.count()))


class SurveyResultsView(SurveyView):
    """``GET /api/ngo/surveys/{id}/results/`` -- counts per answer, 1-4 people
    shown as "<5"; free-text answers to the NGO admin only."""

    def get(self, request, survey_id):
        survey = self.get_survey(survey_id)
        if survey is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        is_admin = IsNgoAdmin().has_permission(request, self)
        return Response(surveys.results(survey, include_text=is_admin))


# ── Her app ─────────────────────────────────────────────────────────────────


def _her_members(user):
    from momcare_platform.modules.pregnancy.community.models import CommunityMember  # noqa: PLC0415

    return CommunityMember.objects.filter(user=user, status=CommunityMember.STATUS_ACTIVE).select_related("ngo")


class MySurveyListView(APIView):
    """``GET /api/my-surveys/`` -- open surveys of the NGOs that hold a record
    of her she linked (and whose audience she is in), with ``answered``.
    Answers are anonymous to the NGO."""

    permission_classes = [IsAuthenticated, IsPatient]

    def get(self, request):
        rows = []
        with transaction.atomic(), bypass_rls():
            members = list(_her_members(request.user))
            open_surveys = list(
                Survey.objects.filter(ngo_id__in=[m.ngo_id for m in members], status=Survey.STATUS_OPEN).order_by(
                    "-opened_at"
                )
            )
            pairs = [(s, m) for m in members for s in open_surveys if s.ngo_id == m.ngo_id]
            # One query for "has she answered" across every survey (her key differs per survey).
            done = set(
                SurveyResponse.objects.filter(
                    respondent_key__in=[surveys.respondent_key(s.pk, m.pk) for s, m in pairs]
                ).values_list("respondent_key", flat=True)
            )
            for survey, member in pairs:
                if surveys.is_eligible(survey, member):
                    rows.append(
                        surveys.public_payload(
                            survey,
                            ngo_name=member.ngo.name,
                            answered_already=surveys.respondent_key(survey.pk, member.pk) in done,
                        )
                    )
        return Response({"count": len(rows), "results": rows})


class MySurveyResponseView(APIView):
    """``POST /api/my-surveys/{id}/responses/ {client_id, answers}`` -- her
    anonymous answer; a replayed client id is the stored one (200), a second
    answer 409."""

    permission_classes = [IsAuthenticated, IsPatient]

    def post(self, request, survey_id):
        serializer = SurveyAnswerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        pk = sync.parse_client_id(survey_id)
        with transaction.atomic(), bypass_rls():
            survey = Survey.objects.filter(pk=pk).first() if pk else None
            member = _her_members(request.user).filter(ngo_id=survey.ngo_id).first() if survey else None
            if survey is None or member is None or not surveys.is_eligible(survey, member):
                return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
            try:
                response, created = surveys.submit(
                    survey,
                    member=member,
                    answers=data["answers"],
                    channel=SurveyResponse.CHANNEL_APP,
                    client_id=data["client_id"],
                )
            except surveys.SurveyError as exc:
                return _error(exc)
        return Response(
            {"id": str(response.pk), "status": "created" if created else "duplicate", "anonymous": True},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )
