"""Her AI assistant: ``GET /api/my-assistant/`` and ``POST /api/my-assistant/ask/``.

Her (patient) account only, and **only once a hospital has enrolled her**
(owner, 21 Dec 2026: a fixed rule, not a setting -- before enrolment ``ask``
answers 403 ``enrolment_required`` whatever ``MOMCARE_APP_FEATURES_ENABLED``
says). Nothing is stored: there is no history, no staff view and no alert
from a question.
"""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.exceptions import APIException
from rest_framework.response import Response

from momcare_platform.core.billing import plus
from momcare_platform.core.common.gating import FeatureGatedView, feature_enabled
from momcare_platform.core.patients.consents import current_state, has_consent
from momcare_platform.core.patients.models import CONSENT_AI_ASSISTANT, CONSENT_GRANTED
from momcare_platform.modules.pregnancy.assistant import screening, services, texts, throttles
from momcare_platform.modules.pregnancy.shared import ENROLMENT_REQUIRED, HerView
from momcare_platform.modules.pregnancy.visits.api.serializers import StrictSerializer

FEATURE = "ai_assistant"
CONSENT_REQUIRED = {
    "detail": "Turn on 'Send my questions to an AI model' in your consents to use the assistant.",
    "code": "consent_required",
    "consent_purpose": CONSENT_AI_ASSISTANT,
}


class EnrolmentRequired(APIException):
    """403 ``enrolment_required``, the her-app features' own refusal."""

    status_code = status.HTTP_403_FORBIDDEN
    default_code = "enrolment_required"

    def __init__(self):
        super().__init__(detail=dict(ENROLMENT_REQUIRED))


def is_enrolled(user) -> bool:
    """A hospital has enrolled her: her account belongs to one."""
    return user.organization_id is not None


def assistant_enabled(user) -> bool:
    """On only for an enrolled woman whose hospital has ``ai_assistant`` on
    (no switch row = on). Never before enrolment: the app-wide list is not
    read for this feature (owner's rule, 21 Dec 2026)."""
    if not is_enrolled(user):
        return False
    return feature_enabled(FEATURE, user.organization_id)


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
    """Her assistant's status: ``{enabled, enrolled, consent, consent_purpose,
    questions_left_today, daily_limit, plan, resets_at, max_question_length, disclaimer}``
    (``?language=en|ur`` for the disclaimer; default her account's language).
    Open while the feature is off, so her app can say why."""

    def get(self, request):
        language = _language(request.query_params.get("language"), request.user)
        plan = plus.plus_for(request.user).plan
        today = throttles.allowance(request, self, plan)
        return Response(
            {
                "enabled": assistant_enabled(request.user),
                "enrolled": is_enrolled(request.user),
                "consent": _consent_status(request.user),
                "consent_purpose": CONSENT_AI_ASSISTANT,
                "questions_left_today": today.left,
                "daily_limit": today.limit,
                "plan": plan,
                "resets_at": today.payload()["resets_at"],
                "max_question_length": services.MAX_QUESTION_CHARS,
                "disclaimer": texts.pick(texts.DISCLAIMER, language),
            }
        )


class MyAssistantAskView(FeatureGatedView, HerView):
    """Ask one question: ``{question, language?}`` -> ``{kind, answer,
    language, danger_signs?, help?, disclaimer}``; ``kind`` is answer,
    danger_sign, crisis, not_answered or unavailable (always 200). 403
    ``enrolment_required`` before a hospital enrols her, 403
    ``feature_disabled`` when her hospital switched it off, 409 ``consent_required`` without her
    ``ai_assistant`` consent, 429 ``daily_limit_reached`` past her plan's day,
    429 past 5 a minute. A question with a danger sign or self-harm words is
    never limited and never counted (no AI call is made for it), and one the
    assistant could not answer (``unavailable``) is given back."""

    feature_key = FEATURE

    def initial(self, request, *args, **kwargs):
        # FeatureGatedView: authentication, permissions, her hospital's switch.
        super().initial(request, *args, **kwargs)
        # The fixed rule: never before a hospital has enrolled her.
        if not is_enrolled(request.user):
            raise EnrolmentRequired()

    def post(self, request):
        serializer = AskSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not has_consent(request.user, CONSENT_AI_ASSISTANT):
            return Response(CONSENT_REQUIRED, status=status.HTTP_409_CONFLICT)
        question = serializer.validated_data["question"]
        plan = None
        if not services.is_urgent(question):
            status_now = plus.plus_for(request.user)
            plan = status_now.plan
            today = throttles.allowance(request, self, plan)
            if today.left == 0:
                return Response(
                    plus.refusal(plus.FEATURE_ASSISTANT, today, status_now),
                    status=status.HTTP_429_TOO_MANY_REQUESTS,
                    headers={"Retry-After": plus.retry_after(today)},
                )
            wait = throttles.take(request, self, (throttles.day_class(plan), throttles.AssistantBurstThrottle))
            if wait is not None:
                self.throttled(request, wait)
        language = serializer.validated_data.get("language") or screening.detect_language(question)
        pregnancy = self.her_pregnancy()
        organization = pregnancy.patient.location.organization if pregnancy is not None else None
        if organization is None and request.user.organization_id is not None:
            organization = request.user.organization
        body = services.ask(request.user, question, language=language, pregnancy=pregnancy, organization=organization)
        if plan is not None and body["kind"] == services.KIND_UNAVAILABLE:
            throttles.give_back(request, self, plan)
        return Response(body, status=status.HTTP_200_OK)
