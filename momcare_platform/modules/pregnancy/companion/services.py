"""Her app's companions: the baby-movement log, contraction sessions and the
birth plan (Phase 19, design P1-P3). See ``models.py`` for the rules and
``guidance.py`` for the sourced wording."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from momcare_platform.core.common import sync
from momcare_platform.core.common.obstetrics import PHASE_POSTNATAL, calculate_gestational_age
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.patients.emergency_contacts import contacts_for, owner_for_user
from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.modules.pregnancy.companion import guidance
from momcare_platform.modules.pregnancy.companion.models import BirthPlan, ContractionSession, FetalMovementLog

# Plausibility of a timed contraction (not a clinical line): a tap that lasted
# under a second is a mis-tap; one over ten minutes is a timer left running.
CONTRACTION_MIN_SECONDS = 1
CONTRACTION_MAX_SECONDS = 10 * 60
MAX_CONTRACTIONS = 200
MAX_SESSION = timedelta(hours=24)
MAX_DURATION_MINUTES = 12 * 60
MAX_COUNT = 1000


class CompanionError(Exception):
    """A refusal the API answers with ``status`` and ``code``."""

    def __init__(self, message: str, *, code: str, status: int = 400, field: str | None = None, **extra):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field
        self.extra = extra

    def body(self) -> dict:
        if self.field:
            return {self.field: [str(self)], "code": self.code, **self.extra}
        return {"detail": str(self), "code": self.code, **self.extra}


def _local_day(pregnancy: Pregnancy, moment: datetime):
    """The calendar day where she is (her branch's zone, else her hospital's):
    the server runs in UTC, so 02:00 in Lahore was still "yesterday" and a
    session in her first hour of 24+0 weeks was refused as too early."""
    return timezone.localtime(moment, resolve_location_tz(pregnancy.patient.location)).date()


def gestational_age_at(pregnancy: Pregnancy, moment: datetime):
    return calculate_gestational_age(pregnancy.edd, _local_day(pregnancy, moment))


def _require_open_antenatal(pregnancy: Pregnancy, what: str) -> None:
    if not pregnancy.is_active:
        raise CompanionError(f"{what} is kept during an open pregnancy.", code="pregnancy_not_active", status=409)
    if pregnancy.phase == PHASE_POSTNATAL:
        raise CompanionError(f"{what} is for pregnancy; your baby has been born.", code="postnatal_phase", status=409)


def hospital_phone(pregnancy: Pregnancy) -> str:
    organization = pregnancy.patient.organization
    return organization.phone or ""


# ── Baby-movement log (P1) ────────────────────────────────────────────────────


def _replay_or_conflict(existing: FetalMovementLog, data: dict) -> FetalMovementLog:
    """The stored log for a replay of the same answer; a conflict for another
    answer under the same ``client_id``."""
    if existing.pattern != data.get("pattern"):
        # Review batch 61: the same entry sent again with a different answer
        # (edited after a lost response) came back "duplicate" with the stored
        # "as usual" -- a "none" was dropped silently.
        raise CompanionError(
            "This entry was already saved with a different answer. Log it again as a new entry; if your "
            "baby is moving less, report it under 'How are you feeling?' or contact your maternity unit now.",
            code="client_id_conflict",
            status=409,
            report_danger_sign="/api/my-symptoms/",
        )
    return existing


@transaction.atomic
def log_movements(pregnancy: Pregnancy, data: dict, *, by) -> tuple[FetalMovementLog, bool]:
    """Store one movement session. "Less than usual" or "none" ALWAYS files the
    ``reduced_fetal_movement`` danger sign in the same transaction, which
    raises (or sharpens) the High symptom alert -- no opt-out, no number
    judged. A replay of the same ``client_id`` returns the stored log and files
    nothing again. Returns ``(log, created)``."""
    client_id = data.get("client_id")
    if client_id is not None:
        existing = FetalMovementLog.objects.filter(pregnancy=pregnancy, client_id=client_id).first()
        if existing is not None:
            return _replay_or_conflict(existing, data), False
    _require_open_antenatal(pregnancy, "The baby-movement log")
    started_at = data["started_at"]
    age = gestational_age_at(pregnancy, started_at)
    # Unknown dating does not block her: a reduction must always be reportable.
    if age is not None and age.weeks < guidance.MOVEMENT_LOG_FROM_WEEKS:
        raise CompanionError(
            f"The movement log starts at {guidance.MOVEMENT_LOG_FROM_WEEKS} weeks. If you are worried about your "
            "baby's movements, report it under 'How are you feeling?' or contact your maternity unit now.",
            code="too_early",
            status=409,
            report_danger_sign="/api/my-symptoms/",
        )
    patient = pregnancy.patient
    try:
        with transaction.atomic():
            log = FetalMovementLog.objects.create(
                organization_id=patient.organization_id,
                patient=patient,
                pregnancy=pregnancy,
                client_id=client_id,
                started_at=started_at,
                duration_minutes=data.get("duration_minutes"),
                movements_counted=data.get("movements_counted"),
                pattern=data["pattern"],
                note=(data.get("note") or "").strip(),
                logged_by=by,
            )
    except IntegrityError:
        # The same offline log arriving twice at once: the other one won.
        winner = FetalMovementLog.objects.filter(pregnancy=pregnancy, client_id=client_id).first()
        if client_id is None or winner is None:
            raise
        # Review batch 65: the race path skipped the answer check, so a "none"
        # arriving beside its own earlier "as usual" was dropped as a duplicate.
        return _replay_or_conflict(winner, data), False
    if log.is_reduced:
        from momcare_platform.modules.pregnancy.symptoms import services as symptoms  # noqa: PLC0415

        pattern = dict(FetalMovementLog.PATTERN_CHOICES)[log.pattern].lower()
        note = f"From her baby-movement log: {pattern}."
        if log.note:
            note = f"{note} {log.note}"
        log.symptom_report = symptoms.create_report(
            pregnancy, signs=["reduced_fetal_movement"], note=note[:2000], by=by
        )
        log.save(update_fields=["symptom_report", "updated_at"])
    return log, True


def movement_payload(log: FetalMovementLog, *, for_her: bool) -> dict:
    age = gestational_age_at(log.pregnancy, log.started_at)
    body: dict[str, Any] = {
        "id": str(log.pk),
        "started_at": log.started_at,
        "duration_minutes": log.duration_minutes,
        "movements_counted": log.movements_counted,
        "pattern": log.pattern,
        "pattern_display": log.get_pattern_display(),
        "note": log.note,
        "gestational_age": str(age) if age else None,
        "reported_as_danger_sign": log.symptom_report_id is not None,
        "created_at": log.created_at,
    }
    if for_her:
        body["client_id"] = str(log.client_id) if log.client_id else None
        body["advice"] = guidance.REDUCED_ADVICE if log.is_reduced else guidance.AS_USUAL_MESSAGE
        body["hospital_phone"] = hospital_phone(log.pregnancy) if log.is_reduced else None
    else:
        body["symptom_report_id"] = str(log.symptom_report_id) if log.symptom_report_id else None
        body["alert_id"] = (
            str(log.symptom_report.alert_id) if log.symptom_report and log.symptom_report.alert_id else None
        )
    return body


# ── Contraction sessions (P2) ─────────────────────────────────────────────────


def _parse_moment(value, label: str) -> datetime:
    try:
        moment = value if isinstance(value, datetime) else parse_datetime(str(value)) if value else None
    except ValueError:  # well formed but impossible (2026-02-30T10:00Z): a 400, never a 500
        moment = None
    if moment is None:
        raise CompanionError(f"{label}: enter a date and time (ISO 8601).", code="invalid_time", field="contractions")
    if timezone.is_naive(moment):
        raise CompanionError(
            f"{label}: the time must carry its zone (ISO 8601 with an offset).",
            code="invalid_time",
            field="contractions",
        )
    return moment


def check_contractions(raw: list) -> list[tuple[datetime, datetime]]:
    """Ordered, not overlapping, each 1 s - 10 min, at most 200, one session
    within 24 hours, inside the sync window (30 days back, 5 minutes ahead)."""
    if not isinstance(raw, list) or not raw:
        raise CompanionError("Send at least one contraction.", code="no_contractions", field="contractions")
    if len(raw) > MAX_CONTRACTIONS:
        raise CompanionError(
            f"At most {MAX_CONTRACTIONS} contractions in one session.", code="too_many", field="contractions"
        )
    pairs: list[tuple[datetime, datetime]] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict) or set(item) != {"start", "end"}:
            raise CompanionError(
                f"Contraction {index}: send exactly 'start' and 'end'.",
                code="invalid_contraction",
                field="contractions",
            )
        start = _parse_moment(item.get("start"), f"Contraction {index} start")
        end = _parse_moment(item.get("end"), f"Contraction {index} end")
        seconds = (end - start).total_seconds()
        if seconds < CONTRACTION_MIN_SECONDS or seconds > CONTRACTION_MAX_SECONDS:
            raise CompanionError(
                f"Contraction {index}: a contraction lasts between {CONTRACTION_MIN_SECONDS} second and "
                f"{CONTRACTION_MAX_SECONDS // 60} minutes.",
                code="implausible_duration",
                field="contractions",
            )
        if pairs and start < pairs[-1][1]:
            raise CompanionError(
                f"Contraction {index} starts before the previous one ended; send them in time order.",
                code="overlapping",
                field="contractions",
            )
        pairs.append((start, end))
    if pairs[-1][1] - pairs[0][0] > MAX_SESSION:
        raise CompanionError("One session spans at most 24 hours.", code="session_too_long", field="contractions")
    for problem in (sync.check_client_time(pairs[0][0]), sync.check_client_time(pairs[-1][1])):
        if problem:
            raise CompanionError(problem, code="invalid_time", field="contractions")
    return pairs


@transaction.atomic
def save_contractions(pregnancy: Pregnancy, data: dict, *, by) -> tuple[ContractionSession, bool]:
    client_id = data.get("client_id")
    if client_id is not None:
        existing = ContractionSession.objects.filter(pregnancy=pregnancy, client_id=client_id).first()
        if existing is not None:
            return existing, False
    _require_open_antenatal(pregnancy, "The contraction timer")
    pairs = check_contractions(data.get("contractions") or [])
    patient = pregnancy.patient
    try:
        with transaction.atomic():
            session = ContractionSession.objects.create(
                organization_id=patient.organization_id,
                patient=patient,
                pregnancy=pregnancy,
                client_id=client_id,
                started_at=pairs[0][0],
                ended_at=pairs[-1][1],
                contractions=[{"start": s.isoformat(), "end": e.isoformat()} for s, e in pairs],
                note=(data.get("note") or "").strip(),
                logged_by=by,
            )
    except IntegrityError:
        winner = ContractionSession.objects.filter(pregnancy=pregnancy, client_id=client_id).first()
        if client_id is None or winner is None:
            raise
        # A session has no answer to compare (the movement log's check reads
        # ``pattern``, which a session does not have: the race answered 500).
        # Like the replay above, the stored session is the answer.
        return winner, False
    return session, True


def _pairs(session: ContractionSession) -> list[tuple[datetime, datetime]]:
    out = []
    for item in session.contractions or []:
        start, end = parse_datetime(item["start"]), parse_datetime(item["end"])
        if start is not None and end is not None:
            out.append((start, end))
    return out


def contraction_numbers(session: ContractionSession) -> dict:
    """Arithmetic only: each duration, each interval (start to start), and
    their averages, in whole seconds. No conclusion is drawn from them."""
    pairs = _pairs(session)
    durations = [round((e - s).total_seconds()) for s, e in pairs]
    intervals = [round((pairs[i][0] - pairs[i - 1][0]).total_seconds()) for i in range(1, len(pairs))]
    return {
        "count": len(pairs),
        "durations_seconds": durations,
        "intervals_seconds": intervals,
        "average_duration_seconds": round(sum(durations) / len(durations)) if durations else None,
        "average_interval_seconds": round(sum(intervals) / len(intervals)) if intervals else None,
        "session_minutes": round((pairs[-1][1] - pairs[0][0]).total_seconds() / 60, 1) if pairs else None,
    }


def contraction_payload(session: ContractionSession, *, for_her: bool) -> dict:
    age = gestational_age_at(session.pregnancy, session.started_at)
    preterm = None if age is None else age.weeks < guidance.TERM_WEEKS
    body: dict[str, Any] = {
        "id": str(session.pk),
        "started_at": session.started_at,
        "ended_at": session.ended_at,
        "contractions": session.contractions,
        "numbers": contraction_numbers(session),
        "note": session.note,
        "gestational_age": str(age) if age else None,
        "before_37_weeks": preterm,
        "created_at": session.created_at,
        "numbers_note": guidance.NUMBERS_NOTE,
    }
    if for_her:
        body["client_id"] = str(session.client_id) if session.client_id else None
        # Before 37 weeks the sourced "contact now" text, whatever the numbers.
        body["advice"] = guidance.LABOUR_GUIDANCE["preterm"] if preterm else None
        body["hospital_phone"] = hospital_phone(session.pregnancy)
    return body


# ── Birth plan (P3) ───────────────────────────────────────────────────────────


def _her_patient(user) -> Patient | None:
    return Patient.objects.filter(user=user).select_related("organization").first()


def _active_pregnancy(patient: Patient | None) -> Pregnancy | None:
    if patient is None:
        return None
    return Pregnancy.objects.filter(patient=patient, status=Pregnancy.STATUS_ACTIVE).first()


def _attach(plan: BirthPlan, pregnancy: Pregnancy) -> BirthPlan:
    plan.pregnancy = pregnancy
    plan.patient = pregnancy.patient
    plan.organization_id = pregnancy.patient.organization_id
    plan.save(update_fields=["pregnancy", "patient", "organization", "updated_at"])
    return plan


def link_unattached_plan(patient: Patient) -> BirthPlan | None:
    """Her draft on her account joins her open pregnancy (and its hospital):
    called at enrolment (``onboard_from_join_request``, via importlib) and when
    a pregnancy is opened for a woman with an app account. Under the bypass:
    the draft belongs to no hospital yet. A pregnancy that already has a plan
    keeps it; the draft stays on her account."""
    if not patient.user_id:
        return None
    with bypass_rls():
        pregnancy = _active_pregnancy(patient)
        if pregnancy is None or BirthPlan.objects.filter(pregnancy=pregnancy).exists():
            return None
        draft = BirthPlan.objects.select_for_update().filter(user_id=patient.user_id, pregnancy__isnull=True).first()
        return _attach(draft, pregnancy) if draft is not None else None


def current_plan(user) -> tuple[BirthPlan | None, Pregnancy | None]:
    """Her plan: the one on her open pregnancy, else the draft on her account.
    Read under the bypass, keyed on her own account (a pre-enrolment draft has
    no hospital for a tenant session to see). Attaches a waiting draft to her
    open pregnancy on the way (the enrolment hook's safety net)."""
    with bypass_rls():
        patient = _her_patient(user)
        pregnancy = _active_pregnancy(patient)
        if pregnancy is not None:
            plan = BirthPlan.objects.filter(pregnancy=pregnancy).first()
            if plan is None:
                draft = BirthPlan.objects.filter(user=user, pregnancy__isnull=True).first()
                plan = _attach(draft, pregnancy) if draft is not None else None
            return plan, pregnancy
        return BirthPlan.objects.filter(user=user, pregnancy__isnull=True).first(), None


PLAN_FIELDS = (
    "planned_place",
    "planned_facility_name",
    "attendant",
    "attendant_name",
    "transport",
    "transport_contact_name",
    "transport_contact_phone",
    "money_set_aside",
    "blood_donor_name",
    "blood_donor_phone",
    "companion_name",
    "companion_phone",
    "items_ready",
    "other_arrangements",
)


def _check_place(data: dict) -> tuple[Any, str]:
    """(organization or None, facility name) for the planned place."""
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    place = data.get("planned_place") or guidance.PLACE_NOT_DECIDED
    if place == guidance.PLACE_HOSPITAL:
        organization_id = data.get("planned_organization")
        if not organization_id:
            raise CompanionError(
                "Choose the hospital (from the hospital list).", code="hospital_required", field="planned_organization"
            )
        # Cross-tenant on purpose, like the hospital directory she picks from:
        # only an approved, active hospital, and only its name is kept.
        with bypass_rls():
            organization = Organization.objects.filter(
                pk=organization_id, status=Organization.STATUS_APPROVED, is_active=True
            ).first()
        if organization is None:
            raise CompanionError(
                "Not a hospital on the MomCare list.", code="unknown_hospital", field="planned_organization"
            )
        return organization, organization.name
    if place == guidance.PLACE_OTHER_FACILITY:
        name = (data.get("planned_facility_name") or "").strip()
        if not name:
            raise CompanionError("Name the facility.", code="facility_name_required", field="planned_facility_name")
        return None, name
    return None, ""


def _check_contacts(user, ids: list) -> list[str]:
    if not ids:
        return []
    mine = {str(c.pk) for c in contacts_for(owner_for_user(user))}
    wanted = [str(i) for i in ids]
    unknown = [i for i in wanted if i not in mine]
    if unknown:
        raise CompanionError(
            "Choose from your own emergency contacts.", code="unknown_contact", field="emergency_contact_ids"
        )
    return list(dict.fromkeys(wanted))


@transaction.atomic
def save_plan(user, data: dict) -> tuple[BirthPlan, bool]:
    """Her whole plan (PUT): every field she does not send goes back to its
    default. Returns ``(plan, created)``."""
    organization, facility_name = _check_place(data)
    contact_ids = _check_contacts(user, data.get("emergency_contact_ids") or [])
    items = list(dict.fromkeys(data.get("items_ready") or []))
    # Her account row locked first (review batch 65): two first PUTs at once
    # both read "no plan" and the second answered a generic 409.
    with bypass_rls():
        type(user).objects.select_for_update().filter(pk=user.pk).exists()
    plan, pregnancy = current_plan(user)
    created = plan is None
    with bypass_rls():
        if plan is not None:
            # Re-read under a lock: the full save below wrote a stale copy back
            # over a clinician's review saved meanwhile (or a draft's attach).
            plan = BirthPlan.objects.select_for_update().get(pk=plan.pk)
        if plan is None:
            plan = BirthPlan(user=user)
            if pregnancy is not None:
                plan.pregnancy = pregnancy
                plan.patient = pregnancy.patient
                plan.organization_id = pregnancy.patient.organization_id
        blank = BirthPlan()  # each field's own default (a fresh list for the JSON ones)
        defaults = {field: getattr(blank, field) for field in PLAN_FIELDS}
        for field in PLAN_FIELDS:
            value = data.get(field, defaults[field])
            setattr(plan, field, value if value is not None else defaults[field])
        plan.planned_organization = organization
        plan.planned_facility_name = facility_name
        plan.items_ready = items
        plan.emergency_contact_ids = contact_ids
        now = timezone.now()
        if data.get("danger_signs_read"):
            plan.danger_signs_read_at = plan.danger_signs_read_at or now
        else:
            plan.danger_signs_read_at = None
        plan.edited_at = now
        plan.save()
    return plan, created


@transaction.atomic
def review_plan(plan: BirthPlan, *, by, note: str) -> BirthPlan:
    plan.reviewed_at = timezone.now()
    plan.reviewed_by = by
    plan.review_note = (note or "").strip()
    plan.save(update_fields=["reviewed_at", "reviewed_by", "review_note", "updated_at"])
    return plan


def plan_contacts(plan: BirthPlan) -> list[dict]:
    """Her chosen emergency contacts as they are NOW (one home for a contact's
    details); a contact she removed since simply drops out."""
    if not plan.emergency_contact_ids:
        return []
    # Under the bypass: a draft's owner is her account, which no tenant session
    # reads before enrolment; only her own contacts are read.
    with bypass_rls():
        owner = plan.patient if plan.patient_id else owner_for_user(plan.user)
        by_id = {str(c.pk): c for c in contacts_for(owner)}
    return [
        {"name": c.name, "relation": c.relation, "phone": c.phone}
        for c in (by_id.get(i) for i in plan.emergency_contact_ids)
        if c is not None
    ]


def plan_core(plan: BirthPlan) -> dict:
    """The plan's own content: what her family may also see (birth_plan view)."""
    from momcare_platform.modules.pregnancy.emergencies.services import ambulance_cover_for  # noqa: PLC0415

    return {
        "planned_place": plan.planned_place,
        "planned_place_display": plan.get_planned_place_display(),
        "planned_facility_name": plan.planned_facility_name,
        "attendant": plan.attendant,
        "attendant_display": plan.get_attendant_display(),
        "attendant_name": plan.attendant_name,
        "transport": plan.transport,
        "transport_display": plan.get_transport_display(),
        "transport_contact_name": plan.transport_contact_name,
        "transport_contact_phone": plan.transport_contact_phone,
        "money_set_aside": plan.money_set_aside or None,
        "blood_donor_name": plan.blood_donor_name,
        "blood_donor_phone": plan.blood_donor_phone,
        "blood_donor_note": "Blood group compatibility is not checked by MomCare.",
        "companion_name": plan.companion_name,
        "companion_phone": plan.companion_phone,
        "items_ready": [{"code": c, "label": guidance.ITEM_LABELS.get(c, c)} for c in plan.items_ready or []],
        "items_missing": [
            {"code": c, "label": guidance.ITEM_LABELS[c]}
            for c in guidance.ITEM_CODES
            if c not in (plan.items_ready or [])
        ],
        "danger_signs_read": plan.danger_signs_read_at is not None,
        "danger_signs_read_at": plan.danger_signs_read_at,
        "emergency_contacts": plan_contacts(plan),
        # Would her SOS reach a verified NGO's ambulance? yes / no / unknown.
        "ambulance_cover": ambulance_cover_for(plan.user_id),
        "other_arrangements": plan.other_arrangements,
    }


def plan_payload(plan: BirthPlan | None, *, for_her: bool) -> dict:
    if plan is None:
        return {
            "exists": False,
            "items": guidance.items_payload(),
            "sources": guidance.BIRTH_PLAN_SOURCES,
            "links": PLAN_LINKS,
        }
    body = {
        "exists": True,
        "id": str(plan.pk),
        **plan_core(plan),
        "edited_at": plan.edited_at,
        "reviewed": plan.reviewed_at is not None,
        "reviewed_at": plan.reviewed_at,
        "review_note": plan.review_note,
        "changed_since_review": plan.changed_since_review,
        "attached_to_pregnancy": plan.pregnancy_id is not None,
        "sources": guidance.BIRTH_PLAN_SOURCES,
    }
    if for_her:
        body["emergency_contact_ids"] = list(plan.emergency_contact_ids or [])
        body["planned_organization_id"] = str(plan.planned_organization_id) if plan.planned_organization_id else None
        body["items"] = guidance.items_payload()
        body["links"] = PLAN_LINKS
    else:
        body["pregnancy_id"] = str(plan.pregnancy_id) if plan.pregnancy_id else None
        body["reviewed_by"] = _reviewer(plan)
    return body


def _reviewer(plan: BirthPlan) -> dict | None:
    from momcare_platform.core.common.people import related_or_none  # noqa: PLC0415

    user = related_or_none(plan, "reviewed_by")
    return None if user is None else {"id": str(user.pk), "name": user.get_full_name() or user.email}


PLAN_LINKS = {
    "emergency_contacts": "/api/my-emergency-contacts/",
    "sos": "/api/my-emergency/sos/",
    "danger_signs": "/api/meta/danger-signs/",
    "hospitals": "/api/hospitals/",
}
