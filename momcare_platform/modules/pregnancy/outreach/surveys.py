"""Beneficiary feedback surveys (Phase 21, design N8).

The NGO admin builds a survey; the women in the NGO's community register answer
it in her app (once her app is linked to her record) or with a field worker.
**Anonymous to the NGO by default**: a response stores no identity, only a
per-survey HMAC of her community record that stops a second answer. Results are
counts per answer with the NGO reports' small-cell rule (1-4 people shown as
"<5", ``outreach.services.people``); free text is shown to the NGO admin only
and never goes into a donor report.
"""

from __future__ import annotations

import hashlib
import hmac

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from momcare_platform.modules.pregnancy.outreach.models import Beneficiary, Programme, Survey, SurveyResponse
from momcare_platform.modules.pregnancy.outreach.services import SUPPRESS_BELOW, SUPPRESSED, people

Q_RATING = "rating"
Q_YES_NO = "yes_no"
Q_CHOICE = "choice"
Q_TEXT = "text"
QUESTION_TYPES = (Q_RATING, Q_YES_NO, Q_CHOICE, Q_TEXT)
MAX_QUESTIONS = 30
MAX_TEXT_ANSWER = 500
RATING_SCALE = (1, 2, 3, 4, 5)


class SurveyError(Exception):
    def __init__(self, message: str, code: str, status: int = 400, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field


def clean_questions(questions) -> list[dict]:
    if not isinstance(questions, list) or not questions:
        raise SurveyError("A survey needs at least one question.", "invalid_questions", field="questions")
    if len(questions) > MAX_QUESTIONS:
        raise SurveyError(f"At most {MAX_QUESTIONS} questions.", "invalid_questions", field="questions")
    cleaned, codes = [], set()
    for index, raw in enumerate(questions):
        where = f"Question {index + 1}"
        if not isinstance(raw, dict):
            raise SurveyError(f"{where} must be an object.", "invalid_questions", field="questions")
        code = str(raw.get("code") or "").strip()
        if not code or code.lower() != code or not code.replace("_", "").isalnum() or len(code) > 40:
            raise SurveyError(
                f"{where}: code, lower-case letters, digits and _.", "invalid_questions", field="questions"
            )
        if code in codes:
            raise SurveyError(f"{where}: code '{code}' is used twice.", "invalid_questions", field="questions")
        codes.add(code)
        text = str(raw.get("text") or "").strip()
        if not text or len(text) > 300:
            raise SurveyError(f"{where}: text of 1 to 300 characters.", "invalid_questions", field="questions")
        kind = raw.get("type")
        if kind not in QUESTION_TYPES:
            raise SurveyError(
                f"{where}: type is one of {', '.join(QUESTION_TYPES)}.", "invalid_questions", field="questions"
            )
        question = {"code": code, "text": text, "type": kind, "required": bool(raw.get("required", False))}
        if raw.get("text_ur"):
            question["text_ur"] = str(raw["text_ur"]).strip()[:300]
        if kind == Q_CHOICE:
            choices = raw.get("choices")
            if not isinstance(choices, list) or not 2 <= len(choices) <= 10:
                raise SurveyError(f"{where}: 2 to 10 choices.", "invalid_questions", field="questions")
            options = [str(c).strip() for c in choices]
            if any(not c or len(c) > 80 for c in options) or len(set(options)) != len(options):
                raise SurveyError(
                    f"{where}: distinct choices of 1 to 80 characters.", "invalid_questions", field="questions"
                )
            question["choices"] = options
        cleaned.append(question)
    return cleaned


def clean_answers(survey: Survey, answers) -> dict:
    if not isinstance(answers, dict):
        raise SurveyError("Answers are an object of question code -> answer.", "invalid_answers", field="answers")
    questions = {q["code"]: q for q in survey.questions}
    unknown = sorted(set(answers) - set(questions))
    if unknown:
        raise SurveyError(f"Not in this survey: {', '.join(unknown)}.", "invalid_answers", field="answers")
    cleaned: dict = {}
    for code, question in questions.items():
        value = answers.get(code)
        if value is None or value == "":
            if question["required"]:
                raise SurveyError(f"'{question['text']}' needs an answer.", "invalid_answers", field="answers")
            continue
        kind = question["type"]
        if kind == Q_RATING and (isinstance(value, bool) or value not in RATING_SCALE):
            raise SurveyError(f"'{question['text']}': a rating from 1 to 5.", "invalid_answers", field="answers")
        if kind == Q_YES_NO and not isinstance(value, bool):
            raise SurveyError(f"'{question['text']}': true or false.", "invalid_answers", field="answers")
        if kind == Q_CHOICE and value not in question["choices"]:
            raise SurveyError(f"'{question['text']}': one of the choices.", "invalid_answers", field="answers")
        if kind == Q_TEXT:
            if not isinstance(value, str) or len(value.strip()) > MAX_TEXT_ANSWER:
                raise SurveyError(
                    f"'{question['text']}': text of at most {MAX_TEXT_ANSWER} characters.",
                    "invalid_answers",
                    field="answers",
                )
            value = value.strip()
        cleaned[code] = value
    if not cleaned:
        raise SurveyError("Answer at least one question.", "invalid_answers", field="answers")
    return cleaned


# ── The admin's workflow ────────────────────────────────────────────────────


def _check_audience(ngo_id, audience: str, programme_id) -> Programme | None:
    if audience == Survey.AUDIENCE_PROGRAMME:
        programme = Programme.objects.filter(pk=programme_id, ngo_id=ngo_id).first() if programme_id else None
        if programme is None:
            raise SurveyError("Choose one of your programmes.", "invalid_programme", field="programme")
        return programme
    if programme_id:
        raise SurveyError(
            "A programme is chosen only for the programme audience.", "invalid_programme", field="programme"
        )
    return None


def create_survey(ngo, *, title: str, description: str, questions, audience: str, programme_id, by) -> Survey:
    programme = _check_audience(ngo.pk, audience, programme_id)
    return Survey.objects.create(
        ngo=ngo,
        title=title.strip(),
        description=(description or "").strip(),
        questions=clean_questions(questions),
        audience=audience,
        programme=programme,
        created_by=by,
    )


def _locked(survey: Survey) -> Survey:
    """Re-read under a row lock: an edit racing "open" wrote the draft status
    back over the open survey, unfreezing its questions."""
    Survey.objects.select_for_update().filter(pk=survey.pk).values_list("pk", flat=True).get()
    survey.refresh_from_db()  # the caller's own object: callers that ignore the return stay current
    return survey


@transaction.atomic
def update_survey(survey: Survey, data: dict) -> Survey:
    survey = _locked(survey)
    if survey.status != Survey.STATUS_DRAFT:
        raise SurveyError("Questions are frozen once a survey opens.", "not_draft", 409)
    if "questions" in data:
        survey.questions = clean_questions(data["questions"])
    for name in ("title", "description"):
        if name in data:
            setattr(survey, name, (data[name] or "").strip())
    if "audience" in data or "programme" in data:
        audience = data.get("audience", survey.audience)
        survey.programme = _check_audience(survey.ngo_id, audience, data.get("programme", survey.programme_id))
        survey.audience = audience
    survey.save(update_fields=["questions", "title", "description", "audience", "programme", "updated_at"])
    return survey


@transaction.atomic
def open_survey(survey: Survey) -> Survey:
    survey = _locked(survey)
    if survey.status != Survey.STATUS_DRAFT:
        raise SurveyError("Only a draft survey can be opened.", "not_draft", 409)
    survey.status, survey.opened_at = Survey.STATUS_OPEN, timezone.now()
    survey.save(update_fields=["status", "opened_at", "updated_at"])
    return survey


@transaction.atomic
def close_survey(survey: Survey) -> Survey:
    survey = _locked(survey)
    if survey.status != Survey.STATUS_OPEN:
        raise SurveyError("Only an open survey can be closed.", "not_open", 409)
    survey.status, survey.closed_at = Survey.STATUS_CLOSED, timezone.now()
    survey.save(update_fields=["status", "closed_at", "updated_at"])
    return survey


# ── Answering ───────────────────────────────────────────────────────────────


def respondent_key(survey_id, member_id) -> str:
    message = f"survey-respondent:{survey_id}:{member_id}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


def is_eligible(survey: Survey, member) -> bool:
    """She belongs to the survey's NGO and audience. A programme survey is for
    the programme's current beneficiaries (through her linked app account,
    which is how a beneficiary is known)."""
    if member.ngo_id != survey.ngo_id or member.status != "active":
        return False
    if survey.audience == Survey.AUDIENCE_ALL_MEMBERS:
        return True
    if member.user_id is None or survey.programme_id is None:
        return False
    return Beneficiary.objects.filter(
        programme_id=survey.programme_id, band_application__applicant_user_id=member.user_id, exited_at__isnull=True
    ).exists()


@transaction.atomic
def submit(survey: Survey, *, member, answers, channel: str, client_id) -> tuple[SurveyResponse, bool]:
    """Store one anonymous response. ``(response, created)``: a replayed client
    id is the stored one; a second response from her is 409."""
    stored = SurveyResponse.objects.filter(survey=survey, client_id=client_id).first()
    if stored is not None:
        return stored, False
    if survey.status != Survey.STATUS_OPEN:
        raise SurveyError("This survey is not open.", "survey_not_open", 409)
    if not is_eligible(survey, member):
        raise SurveyError("Survey not found.", "not_found", 404)
    cleaned = clean_answers(survey, answers)
    try:
        with transaction.atomic():
            response = SurveyResponse.objects.create(
                ngo_id=survey.ngo_id,
                survey=survey,
                client_id=client_id,
                respondent_key=respondent_key(survey.pk, member.pk),
                channel=channel,
                answers=cleaned,
            )
    except IntegrityError as exc:
        if "survey_one_response_per_respondent" in str(exc):
            raise SurveyError("She has already answered this survey.", "already_answered", 409) from None
        raise
    return response, True


def answered(survey: Survey, member) -> bool:
    return SurveyResponse.objects.filter(survey=survey, respondent_key=respondent_key(survey.pk, member.pk)).exists()


# ── Payloads ────────────────────────────────────────────────────────────────


def survey_payload(survey: Survey, *, response_count: int | None = None) -> dict:
    body = {
        "id": str(survey.pk),
        "title": survey.title,
        "description": survey.description,
        "questions": survey.questions,
        "status": survey.status,
        "audience": survey.audience,
        "programme": ({"id": str(survey.programme.pk), "name": survey.programme.name} if survey.programme else None),
        "opened_at": survey.opened_at,
        "closed_at": survey.closed_at,
        "created_at": survey.created_at,
        "updated_at": survey.updated_at,
    }
    if response_count is not None:
        body["responses"] = people(response_count)
    return body


def public_payload(survey: Survey, *, ngo_name: str, answered_already: bool) -> dict:
    """What her app shows: the questions, never anyone's answers or counts."""
    return {
        "id": str(survey.pk),
        "ngo": ngo_name,
        "title": survey.title,
        "description": survey.description,
        "questions": survey.questions,
        "answered": answered_already,
        "anonymous": True,
    }


WITHHELD = "withheld"


def protected_counts(counts: dict) -> dict:
    """Each answer's count with small cells hidden so that none can be read
    back. "<5" alone failed (review batch 36): beside an exact total and the
    other exact cells, 6 answers shown as yes 5, no "<5" meant no = 1. So a
    hidden cell never stands alone: the smallest shown counts are withheld with
    it until at least two are hidden and they hold 5 or more people between
    them. A withheld count of 5 or more reads "withheld" (never a false "<5")."""
    hidden = {key for key, n in counts.items() if 0 < n < SUPPRESS_BELOW}
    if hidden:
        shown = sorted((n, key) for key, n in counts.items() if n > 0 and key not in hidden)
        while shown and (len(hidden) < 2 or sum(counts[key] for key in hidden) < SUPPRESS_BELOW):
            hidden.add(shown.pop(0)[1])
    return {
        key: (n if key not in hidden else SUPPRESSED if n < SUPPRESS_BELOW else WITHHELD) for key, n in counts.items()
    }


def results(survey: Survey, *, include_text: bool) -> dict:
    """Counts per answer, 1-4 shown as "<5"; a rating's mean only over 5 or
    more answers; free text only for the NGO admin (``include_text``)."""
    rows = list(SurveyResponse.objects.filter(survey=survey).values_list("answers", flat=True))
    total = len(rows)
    out = []
    for question in survey.questions:
        code, kind = question["code"], question["type"]
        given = [r[code] for r in rows if code in r]
        item: dict = {"code": code, "text": question["text"], "type": kind, "answered": people(len(given))}
        if kind == Q_RATING:
            item["counts"] = protected_counts({str(v): sum(1 for g in given if g == v) for v in RATING_SCALE})
            # A mean beside hidden cells (and the exact total) can solve for them.
            hides = any(not isinstance(n, int) for n in item["counts"].values())
            item["mean"] = round(sum(given) / len(given), 1) if len(given) >= SUPPRESS_BELOW and not hides else None
        elif kind == Q_YES_NO:
            item["counts"] = protected_counts({"yes": sum(1 for g in given if g is True), "no": given.count(False)})
        elif kind == Q_CHOICE:
            item["counts"] = protected_counts({c: given.count(c) for c in question["choices"]})
        elif include_text:
            item["texts"] = sorted(given, key=lambda t: (len(t), t))
        else:
            item["texts"] = None
        out.append(item)
    return {
        "survey": survey_payload(survey),
        "responses": people(total),
        "questions": out,
        "suppression": f"Counts of 1 to {SUPPRESS_BELOW - 1} people are shown as '{SUPPRESSED}'; so that none can be "
        f"worked out from the total, the next smallest count is '{WITHHELD}' with it; a rating's mean needs "
        f"{SUPPRESS_BELOW} or more answers and no hidden count.",
        "free_text": "Shown to the NGO admin only; never in a donor report." if include_text else "Admin only.",
        "anonymous": True,
    }
