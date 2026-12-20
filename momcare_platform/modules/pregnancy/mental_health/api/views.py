"""EPDS / PHQ-9 endpoints (Phase 18, design C4). Feature key ``mental_health_screening``.

Web (clinicians only -- provider, nurse, care manager; never the hospital
administrator, who sees counts in reports; scoped to the caller's hospital
before every lookup, so another hospital's row is a 404):

- ``GET|POST /api/pregnancies/{id}/mental-health-screenings/`` -- her
  screenings on this pregnancy; record one asked at a visit (``interview``);
- ``GET  /api/mental-health-screenings/{id}/`` -- one, with its answers;
- ``POST /api/mental-health-screenings/{id}/follow-ups/`` -- what was done
  about a positive screen (takes her off the follow-up care activity).

Meta (any signed-in account): ``GET /api/meta/screening-instruments/`` and
``GET /api/meta/screening-instruments/{epds|phq9}/?language=``.

Mobile (hers): ``GET|POST /api/my-mental-health-screenings/`` -- her own,
completed in the app (``self``): her answers and the date, never a score or a
label; a self-harm answer shows the crisis text.
"""

from __future__ import annotations

import uuid

from django.db.models import Prefetch
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.common import sync
from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.people import related_or_none
from momcare_platform.core.common.permissions import IsClinician, IsHospitalStaff
from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.content.public import helplines_for
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.mental_health import instruments, services
from momcare_platform.modules.pregnancy.mental_health.models import MentalHealthScreening, ScreeningFollowUp
from momcare_platform.modules.pregnancy.shared import (
    ENROLMENT_REQUIRED,
    PREGNANCY_NOT_FOUND,
    HerView,
    StaffScopedView,
    as_uuid,
)
from momcare_platform.modules.pregnancy.visits.api.serializers import StrictSerializer

FEATURE = "mental_health_screening"
NOT_FOUND = {"detail": "Screening not found."}
NOTE_MAX = 2000

# Shown to her when she answered the self-harm question above zero. Our own
# words (English + Urdu, the Urdu unreviewed). Phase 20: the country's crisis
# helplines are reviewed content (``core/content``, kind ``crisis_helpline``),
# shown beside her hospital's phone once approved.
CRISIS_TEXT = {
    "en": (
        "If you are thinking about harming yourself, please call {hospital} now{phone}, or go to the nearest "
        "hospital emergency department. You are not alone. Your care team has been told and will contact you."
    ),
    "ur": (
        "اگر آپ کے ذہن میں خود کو نقصان پہنچانے کے خیالات آ رہے ہیں تو براہِ کرم ابھی {hospital} کو فون کریں{phone}، "
        "یا قریبی ہسپتال کے ایمرجنسی میں جائیں۔ آپ اکیلی نہیں ہیں۔ آپ کی نگہداشت ٹیم کو بتا دیا گیا ہے اور وہ آپ سے رابطہ کرے گی۔"
    ),
}
THANKS = {
    "en": "Completed on {day}. Thank you -- your care team will look at it.",
    "ur": "{day} کو مکمل ہوا۔ شکریہ -- آپ کی نگہداشت ٹیم اسے دیکھے گی۔",
}


class ScreeningInputSerializer(StrictSerializer):
    instrument = serializers.ChoiceField(choices=instruments.CODE_CHOICES)
    answers = serializers.ListField(child=serializers.JSONField(), allow_empty=False, max_length=12)
    language = serializers.CharField(required=False, default="en", max_length=5)
    completed_at = serializers.DateTimeField(required=False)
    client_id = serializers.UUIDField(required=False, allow_null=True)

    def validate_completed_at(self, value):
        problem = sync.check_client_time(value)
        if problem:
            raise serializers.ValidationError(problem)
        return value


class FollowUpInputSerializer(StrictSerializer):
    outcome = serializers.ChoiceField(choices=ScreeningFollowUp.OUTCOME_CHOICES)
    note = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)


def _person(user) -> dict | None:
    return None if user is None else {"id": str(user.pk), "name": user.get_full_name() or user.email}


def _answers(screening: MentalHealthScreening) -> list[dict]:
    definition = screening.definition
    return [
        {
            "number": item.number,
            "question": item.text,
            "answer": item.options[index].text,
            "option_index": index,
            "score": item.score_of(index) if item.scored else None,
        }
        for item, index in zip(definition.items, screening.answers, strict=False)
    ]


def staff_payload(screening: MentalHealthScreening) -> dict:
    definition = screening.definition
    follow_ups = list(screening.follow_ups.all())
    return {
        "id": str(screening.pk),
        "patient_id": str(screening.patient_id),
        "pregnancy_id": str(screening.pregnancy_id),
        "instrument": screening.instrument,
        "instrument_name": definition.short_name,
        "mode": screening.mode,
        "language": screening.language,
        "phase": screening.phase,
        "completed_at": screening.completed_at,
        "answers": _answers(screening),
        "total_score": screening.total_score,
        "max_score": definition.max_score,
        "self_harm_item_score": screening.self_harm_item_score,
        # Computed on read from the immutable answers; never stored.
        "interpretation": instruments.interpretation(
            definition, screening.total_score, screening.self_harm_item_score
        ),
        "alert_id": str(screening.alert_id) if screening.alert_id else None,
        "needs_follow_up": screening.needs_follow_up,
        "follow_up_pending": screening.needs_follow_up and not follow_ups,
        "follow_ups": [
            {
                "id": str(f.pk),
                "outcome": f.outcome,
                "outcome_display": f.get_outcome_display(),
                "note": f.note,
                "recorded_by": _person(related_or_none(f, "recorded_by")),
                "created_at": f.created_at,
            }
            for f in follow_ups
        ],
        "submitted_by": _person(related_or_none(screening, "submitted_by")),
        "citation": definition.citation,
        "notice": definition.notice,
        "clinical_review": "Not reviewed by an obstetrician or a psychiatrist.",
    }


def crisis_text(organization) -> dict:
    phone = f" on {organization.phone}" if getattr(organization, "phone", "") else ""
    phone_ur = f" ({organization.phone})" if getattr(organization, "phone", "") else ""
    return {
        "en": CRISIS_TEXT["en"].format(hospital=organization.name, phone=phone),
        "ur": CRISIS_TEXT["ur"].format(hospital=organization.name, phone=phone_ur),
    }


def her_payload(screening: MentalHealthScreening, organization) -> dict:
    """What she sees: the questionnaire's name, when, her own answers, and a
    plain message. Never the score, the threshold or a label."""
    # Her calendar day, not the server's UTC one (01:00 in Lahore is still "yesterday" in UTC).
    day = f"{timezone.localtime(screening.completed_at, resolve_location_tz(screening.patient.location)):%d %b %Y}"
    body = {
        "id": str(screening.pk),
        "instrument": screening.instrument,
        "instrument_name": screening.definition.short_name,
        "completed_at": screening.completed_at,
        "answers": [
            {"number": a["number"], "question": a["question"], "answer": a["answer"]} for a in _answers(screening)
        ],
        "message": {lang: text.format(day=day) for lang, text in THANKS.items()},
        "support": None,
    }
    if screening.self_harm_item_score > 0:
        body["support"] = {
            "care_team_will_contact_you": True,
            "crisis_text": crisis_text(organization),
            # Phase 20: her hospital's country's crisis helplines, once a
            # platform admin has entered and approved them (null until then;
            # nothing is seeded -- her hospital's phone is always above).
            "helplines": helplines_for(getattr(organization, "country_code", "")),
        }
    return body


def _with_people(queryset, organization_id):
    # NOT NULL authors: prefetched from this hospital only (Phase 11 rule).
    people = User.objects.filter(organization_id=organization_id).only("id", "first_name", "last_name", "email")
    return queryset.prefetch_related(
        Prefetch("submitted_by", queryset=people),
        Prefetch(
            "follow_ups",
            queryset=ScreeningFollowUp.objects.order_by("created_at").prefetch_related(
                Prefetch("recorded_by", queryset=people)
            ),
        ),
    )


def _input_error(exc: services.ScreeningError) -> Response:
    return Response(exc.body(), status=exc.status)


class ScreeningStaffView(FeatureGatedView, StaffScopedView):
    feature_key = FEATURE
    permission_classes = [IsAuthenticated, IsClinician]
    organization_lookup = "organization"

    def screenings(self):
        return self.scope_to_organization(MentalHealthScreening.objects.all())


class PregnancyScreeningListCreateView(ScreeningStaffView):
    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        queryset = _with_people(self.screenings().filter(pregnancy=pregnancy), request.user.organization_id)
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-completed_at", "id"), request, view=self)
        return paginator.get_paginated_response([staff_payload(s) for s in page])

    def post(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ScreeningInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            screening, created = services.record_screening(
                pregnancy,
                instrument=data["instrument"],
                answers=data["answers"],
                mode=MentalHealthScreening.MODE_INTERVIEW,
                by=request.user,
                language=data.get("language") or "en",
                completed_at=data.get("completed_at"),
                client_id=data.get("client_id"),
            )
        except services.ScreeningError as exc:
            return _input_error(exc)
        screening = _with_people(self.screenings().filter(pk=screening.pk), request.user.organization_id).get()
        return Response(staff_payload(screening), status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class ScreeningDetailView(ScreeningStaffView):
    def _screening(self, screening_id):
        pk = as_uuid(screening_id)
        if pk is None:
            return None
        return _with_people(self.screenings().filter(pk=pk), self.request.user.organization_id).first()

    def get(self, request, screening_id):
        screening = self._screening(screening_id)
        if screening is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(staff_payload(screening))


class ScreeningFollowUpView(ScreeningDetailView):
    def post(self, request, screening_id):
        screening = self._screening(screening_id)
        if screening is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = FollowUpInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            services.record_follow_up(
                screening,
                outcome=serializer.validated_data["outcome"],
                note=serializer.validated_data.get("note") or "",
                by=request.user,
            )
        except services.ScreeningError as exc:
            return _input_error(exc)
        return Response(staff_payload(self._screening(screening.pk)), status=status.HTTP_201_CREATED)


class InstrumentListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(
            {
                "instruments": [
                    {"code": i.code, "name": i.name, "short_name": i.short_name, "languages": list(i.languages)}
                    for i in instruments.INSTRUMENTS.values()
                ],
                "language_note": instruments.LANGUAGE_NOTE,
            }
        )


class InstrumentDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, code):
        definition = instruments.INSTRUMENTS.get(code)
        if definition is None:
            return Response({"detail": "Unknown questionnaire.", "codes": list(instruments.INSTRUMENTS)}, status=404)
        language = request.query_params.get("language") or "en"
        if language not in definition.languages:
            return Response(
                {
                    "language": [f"{definition.short_name} is available in: {', '.join(definition.languages)}."],
                    "code": "language_not_available",
                    "language_note": instruments.LANGUAGE_NOTE,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        # Her app draws the questionnaire from here: she never sees a score,
        # the cut-off or a label (design C4), so option scores and the
        # threshold go to hospital staff only.
        if IsHospitalStaff().has_permission(request, self):
            return Response(instruments.payload(definition))
        body = instruments.payload(definition, with_scores=False)
        for key in ("max_score", "threshold", "threshold_note"):
            body.pop(key, None)
        return Response(body)


class MyScreeningListCreateView(FeatureGatedView, HerView):
    feature_key = FEATURE

    def _stored_replay(self, request):
        client_id = request.data.get("client_id") if isinstance(request.data, dict) else None
        try:
            client_id = uuid.UUID(str(client_id)) if client_id else None
        except ValueError:
            return None
        if client_id is None:
            return None
        return (
            self.her_rows(MentalHealthScreening.objects.filter(client_id=client_id))
            .select_related("organization", "patient__location__organization")
            .first()
        )

    def get(self, request):
        if request.user.organization_id is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        queryset = (
            self.her_rows(MentalHealthScreening.objects.all())
            # Her branch: the message dates the screening on her local day.
            .select_related("organization", "patient__location__organization")
            .order_by("-completed_at", "id")
        )
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response([her_payload(s, s.organization) for s in page])

    def post(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            # Review batch 64: her app's replay of a screening saved before the
            # discharge gets the stored row, never "enrolment required" (the
            # service's replay rule was never reached from her app).
            stored = self._stored_replay(request)
            if stored is not None:
                return Response(her_payload(stored, stored.organization), status=status.HTTP_200_OK)
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = ScreeningInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            screening, created = services.record_screening(
                pregnancy,
                instrument=data["instrument"],
                answers=data["answers"],
                mode=MentalHealthScreening.MODE_SELF,
                by=request.user,
                language=data.get("language") or "en",
                completed_at=data.get("completed_at"),
                client_id=data.get("client_id"),
            )
        except services.ScreeningError as exc:
            return _input_error(exc)
        return Response(
            her_payload(screening, pregnancy.patient.organization),
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )
