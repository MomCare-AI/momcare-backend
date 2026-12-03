"""What a family member sees -- built field by field (Phase 19, design P4).

Five fixed, read-only views, each a function below; nothing else is ever
returned to a family account. Built under ``bypass_rls()`` (the follower
belongs to no tenant, so every hospital table reads zero rows for their
session) and filtered on the ONE woman their open grant names, like the NGO
case payload. Never readings, risk level (an alert's level included: it reads
as her risk), labs, documents, notes, care plans, screenings, her surname or
any id of her record; a mental-health alert is never listed (design X2).
``tests/test_phase19_family.py`` walks every payload for forbidden keys.
"""

from __future__ import annotations

from django.utils import timezone

from momcare_platform.core.common.gating import feature_enabled
from momcare_platform.core.common.obstetrics import PHASE_POSTNATAL, trimester_for
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.modules.pregnancy.family.models import (
    SCOPE_ALERTS,
    SCOPE_APPOINTMENTS,
    SCOPE_BIRTH_PLAN,
    SCOPE_EMERGENCY,
    SCOPE_PREGNANCY_PROGRESS,
    SCOPES,
    FamilyAccessGrant,
)

MAX_ALERTS = 20
MAX_APPOINTMENTS = 10

ALERT_STATUS_TEXT = {
    "open": "Her care team has been alerted.",
    "acknowledged": "Her care team is looking into it.",
    "resolved": "Closed.",
}
EMERGENCY_STATUS_TEXT = {
    "requested": "Help has been requested.",
    "accepted": "An ambulance service has accepted the request.",
    "dispatched": "An ambulance has been sent.",
    "en_route": "The ambulance is on its way.",
    "arrived": "The ambulance has arrived.",
    "handed_to_hospital": "She has been handed over to the hospital.",
}


class _Context:
    """Her account, record and open pregnancy, read once per payload."""

    def __init__(self, grant: FamilyAccessGrant):
        self.grant = grant
        self.her = grant.patient_user
        self.patient = Patient.objects.filter(user=self.her).select_related("organization").first()
        self.pregnancy = (
            Pregnancy.objects.filter(patient=self.patient, status=Pregnancy.STATUS_ACTIVE)
            .select_related("birth_record")
            .first()
            if self.patient is not None
            else None
        )

    @property
    def organization(self):
        return self.patient.organization if self.patient is not None else None

    def switched_off(self, key: str) -> bool:
        return self.patient is not None and not feature_enabled(key, self.patient.organization_id)


def _unavailable(reason: str) -> dict:
    return {"available": False, "reason": reason}


def pregnancy_progress(ctx: _Context) -> dict:
    """The week, or "after the birth" -- never a date, a phase number or a value."""
    if ctx.patient is None:
        return {"available": True, "stage": "not_enrolled"}
    pregnancy = ctx.pregnancy
    if pregnancy is None:
        return {"available": True, "stage": "no_open_pregnancy"}
    if pregnancy.phase == PHASE_POSTNATAL:
        return {"available": True, "stage": "after_birth"}
    age = pregnancy.gestational_age
    return {
        "available": True,
        "stage": "pregnant",
        "weeks": age.weeks if age is not None else None,
        "trimester": trimester_for(age),
    }


def appointments(ctx: _Context) -> dict:
    """Upcoming booked appointments: when, where, what kind, in person or video
    (never the video link, the clinician, her reason or a staff note)."""
    from momcare_platform.modules.pregnancy.appointments.models import Appointment  # noqa: PLC0415

    if ctx.patient is None:
        return {"available": True, "upcoming": []}
    if ctx.switched_off("appointments"):
        return _unavailable("feature_disabled")
    rows = (
        Appointment.objects.filter(
            patient=ctx.patient, status=Appointment.STATUS_BOOKED, starts_at__gte=timezone.now()
        )
        .select_related("location")
        .order_by("starts_at")[:MAX_APPOINTMENTS]
    )
    return {
        "available": True,
        "upcoming": [
            {
                "starts_at": a.starts_at,
                "ends_at": a.ends_at,
                "type": a.appointment_type,
                "type_display": a.get_appointment_type_display(),
                "place": a.location.name,
                "mode": a.mode,
            }
            for a in rows
        ],
    }


def birth_plan(ctx: _Context) -> dict:
    from momcare_platform.modules.pregnancy.companion import services as companion  # noqa: PLC0415

    if ctx.switched_off("birth_plan"):
        return _unavailable("feature_disabled")
    plan, _pregnancy = companion.current_plan(ctx.her)
    if plan is None:
        return {"available": True, "exists": False}
    return {"available": True, "exists": True, **companion.plan_core(plan)}


def alerts(ctx: _Context) -> dict:
    """Her alert history in the plain words of her own app and the family
    email -- never the level, the tier, who was told, or any mental-health
    alert."""
    from momcare_platform.modules.pregnancy.alerts.models import Alert  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.alerts.notifications import plain_reasons  # noqa: PLC0415

    if ctx.patient is None:
        return {"available": True, "history": []}
    rows = (
        Alert.objects.filter(pregnancy__patient=ctx.patient)
        .exclude(source=Alert.SOURCE_MENTAL_HEALTH)
        .select_related("assessment")
        .order_by("-raised_at", "id")[:MAX_ALERTS]
    )
    return {
        "available": True,
        "history": [
            {
                "raised_at": a.raised_at,
                "status": a.status,
                "status_text": ALERT_STATUS_TEXT.get(a.status, ""),
                "reasons": plain_reasons(a),
                "resolved_at": a.resolved_at,
            }
            for a in rows
        ],
    }


def emergency(ctx: _Context) -> dict:
    """An open emergency's status and her hospital's phone -- never where she
    is, the callback number, the NGO's crew or the case id."""
    from momcare_platform.modules.pregnancy.emergencies.models import EmergencyCase  # noqa: PLC0415

    case = (
        EmergencyCase.objects.filter(patient_user=ctx.her, status__in=EmergencyCase.OPEN_STATUSES)
        .order_by("-requested_at")
        .first()
    )
    organization = ctx.organization
    body = {
        "available": True,
        "open": case is not None,
        "hospital_name": organization.name if organization is not None else None,
        "hospital_phone": (organization.phone or None) if organization is not None else None,
    }
    if case is not None:
        body.update(
            {
                "status": case.status,
                "status_text": EMERGENCY_STATUS_TEXT.get(case.status, ""),
                "requested_at": case.requested_at,
            }
        )
    return body


SECTIONS = {
    SCOPE_PREGNANCY_PROGRESS: pregnancy_progress,
    SCOPE_APPOINTMENTS: appointments,
    SCOPE_BIRTH_PLAN: birth_plan,
    SCOPE_ALERTS: alerts,
    SCOPE_EMERGENCY: emergency,
}
assert set(SECTIONS) == set(SCOPES)  # noqa: S101 - one builder per fixed view


def header(ctx: _Context) -> dict:
    organization = ctx.organization
    return {
        "grant_id": str(ctx.grant.pk),
        "first_name": ctx.her.first_name or (ctx.patient.first_name if ctx.patient is not None else ""),
        "relation": ctx.grant.relation,
        "hospital_name": organization.name if organization is not None else None,
        "scopes": [s for s in SCOPES if s in (ctx.grant.scopes or [])],
    }


def build(grant: FamilyAccessGrant, *, only: str | None = None) -> dict:
    """The header plus every granted view (or just ``only``, which the caller
    has already checked is granted)."""
    with bypass_rls():
        ctx = _Context(grant)
        wanted = [only] if only else [s for s in SCOPES if s in (grant.scopes or [])]
        body = header(ctx)
        body["views"] = {scope: SECTIONS[scope](ctx) for scope in wanted}
        body["generated_at"] = timezone.now()
    return body


def list_row(grant: FamilyAccessGrant) -> dict:
    with bypass_rls():
        return {
            **header(_Context(grant)),
            "available": feature_enabled("family_access", grant.patient_user.organization_id),
        }
