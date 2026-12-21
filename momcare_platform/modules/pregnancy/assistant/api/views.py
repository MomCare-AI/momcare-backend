"""Her AI assistant: ``GET /api/my-assistant/`` and ``POST /api/my-assistant/ask/``.

Her (patient) account only, before enrolment too. Nothing is stored: there is
no history, no staff view and no alert from a question.
"""

from __future__ import annotations

from django.conf import settings
from rest_framework import serializers, status
from rest_framework.response import Response

from momcare_platform.core.common.gating import FeatureDisabled, FeatureGatedView, feature_enabled
from momcare_platform.core.patients.consents import current_state, has_consent
from momcare_platform.core.patients.models import CONSENT_AI_ASSISTANT, CONSENT_GRANTED
from momcare_platform.modules.pregnancy.assistant import screening, services, texts, throttles
from momcare_platform.modules.pregnancy.shared import HerView
from momcare_platform.modules.pregnancy.visits.api.serializers import StrictSerializer

FEATURE = "ai_assistant"
CONSENT_REQUIRED = {
    "detail": "Turn on 'Send my questions to an AI model' in your consents to use the assistant.",
    "code": "consent_required",
    "consent_purpose": CONSENT_AI_ASSISTANT,
}


def assistant_enabled(user) -> bool:
    """The design's rule (decision 2): once she is enrolled, her hospital's
    ``ai_assistant`` switch (as ``FeatureGatedView`` checks every switchable
    feature); before enrolment there is no hospital, so the app-wide rollout
    key in ``MOMCARE_APP_FEATURES_ENABLED`` decides -- the AI is never asked
    on her behalf while both are absent."""
    if user.organization_id is not None:
        return feature_enabled(FEATURE, user.organization_id)
    return FEATURE in set(getattr(settings, "MOMCARE_APP_FEATURES_ENABLED", []))


def _consent_status(user) -> str:
    row = current_state(user)[CONSENT_AI_ASSISTANT]
    if row is None:
        return "never_asked"
    return "granted" if row.status == CONSENT_GRANTED else "withdrawn"


def _language(value, user) -> str:
    if value in texts.LANGUAGES:
        return value
    return user.language if getattr(user, "language", None) in texts.LANGUAGES else "en"


class AskSerializer(StrictSerializer):
    question = serializers.CharField(max_length=services.MAX_QUESTION_CHARS, trim_whitespace=True)
    language = serializers.ChoiceField(choices=texts.LANGUAGES, required=False)


class MyAssistantView(HerView):
    """Her assistant's status: ``{enabled, consent, consent_purpose,
    questions_left_today, daily_limit, max_question_length, disclaimer}``
    (``?language=en|ur`` for the disclaimer; default her account's language).
    Open while the feature is off, so her app can say why."""

    def get(self, request):
        language = _language(request.query_params.get("language"), request.user)
        return Response(
            {
                "enabled": assistant_enabled(request.user),
                "consent": _consent_status(request.user),
                "consent_purpose": CONSENT_AI_ASSISTANT,
                "questions_left_today": throttles.questions_left_today(request, self),
                "daily_limit": throttles.daily_limit(),
                "max_question_length": services.MAX_QUESTION_CHARS,
                "disclaimer": texts.pick(texts.DISCLAIMER, language),
            }
        )


class MyAssistantAskView(FeatureGatedView, HerView):
    """Ask one question: ``{question, language?}`` -> ``{kind, answer,
    language, danger_signs?, help?, disclaimer}``; ``kind`` is answer,
    danger_sign, crisis, not_answered or unavailable (always 200). 403
    ``feature_disabled`` when off, 409 ``consent_required`` without her
    ``ai_assistant`` consent, 429 past 10 a day / 5 a minute."""

    feature_key = FEATURE

    def initial(self, request, *args, **kwargs):
        # FeatureGatedView: her hospital's switch once she is enrolled.
        super().initial(request, *args, **kwargs)
        # Before enrolment (no hospital to switch): the app-wide rollout key.
        if not assistant_enabled(request.user):
            raise FeatureDisabled(FEATURE)

    def post(self, request):
        serializer = AskSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not has_consent(request.user, CONSENT_AI_ASSISTANT):
            return Response(CONSENT_REQUIRED, status=status.HTTP_409_CONFLICT)
        wait = throttles.take(request, self)
        if wait is not None:
            self.throttled(request, wait)
        question = serializer.validated_data["question"]
        language = serializer.validated_data.get("language") or screening.detect_language(question)
        pregnancy = self.her_pregnancy()
        organization = pregnancy.patient.location.organization if pregnancy is not None else None
        if organization is None and request.user.organization_id is not None:
            organization = request.user.organization
        body = services.ask(request.user, question, language=language, pregnancy=pregnancy, organization=organization)
        return Response(body, status=status.HTTP_200_OK)
