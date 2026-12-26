"""``GET /api/my-home/`` -- the patient app's home screen in one call (MC-036, MC-004).

Everything here is read-only and already available, one piece at a time, from
her other ``my-`` endpoints; this only gathers it so the app's first screen is
one round trip. The same rules hold: her own record only, scoped to her
hospital first; staff-internal fields never appear; an absent value stays
absent (``None``), never a normal-looking default.

Before enrolment (no hospital pregnancy) the answer is ``enrolled: false``
with only what does not need one: her unread notification count.
"""

from __future__ import annotations

from django.db.models import F
from django.utils import timezone
from rest_framework.response import Response

from momcare_platform.core.common.obstetrics import (
    PHASE_POSTNATAL,
    calculate_gestational_age,
    postnatal_day,
    trimester_for,
)
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.organization.features import features_for
from momcare_platform.core.patients.baseline import clinical_baseline
from momcare_platform.modules.pregnancy.adherence import services as adherence
from momcare_platform.modules.pregnancy.appointments.api.serializers import MyAppointmentSerializer
from momcare_platform.modules.pregnancy.appointments.models import Appointment
from momcare_platform.modules.pregnancy.delivery import pnc_schedule
from momcare_platform.modules.pregnancy.delivery import services as delivery
from momcare_platform.modules.pregnancy.guidance import services as guidance
from momcare_platform.modules.pregnancy.guidance.models import PatientInstruction
from momcare_platform.modules.pregnancy.labs.models import LabReview
from momcare_platform.modules.pregnancy.shared import HerView, local_today
from momcare_platform.modules.pregnancy.visits import schedule as anc_schedule
from momcare_platform.modules.pregnancy.visits import services as visit_services
from momcare_platform.modules.pregnancy.vitals import devices as device_services
from momcare_platform.modules.pregnancy.vitals.api.patient_views import CONTACT_MESSAGE, RISK_NOTICE
from momcare_platform.modules.pregnancy.vitals.api.serializers import (
    MyDeviceSerializer,
    PatientVitalReadingSerializer,
    plain_reason,
)
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment
from momcare_platform.modules.pregnancy.vitals.services import current_risk, latest_readings

# The assessment's per-vital categories, as labels beside the values.
_STATUS_FIELDS = {
    "blood_pressure": "bp_category",
    "heart_rate": "heart_rate_category",
    "temperature": "temperature_category",
    "blood_glucose": "glucose_category",
    "hemoglobin": "hemoglobin_category",
}


def _unread_notifications(user) -> int:
    # Her feed includes pre-enrolment rows with no hospital, so it is read
    # through the bypass with the recipient filter, like ``my-notifications``.
    with bypass_rls():
        return Notification.objects.filter(recipient=user, is_read=False).count()


def _latest_vitals(pregnancy) -> dict | None:
    reading = latest_readings(pregnancy)
    if reading is None:
        return None
    assessment = reading.risk_assessments.order_by("-assessed_at").first()
    labels = {}
    if assessment is not None:
        current = assessment.current_categories()
        labels = {key: current[field] or None for key, field in _STATUS_FIELDS.items()}
    return {"reading": PatientVitalReadingSerializer(reading).data, "status_labels": labels}


def _risk(pregnancy) -> dict | None:
    current = current_risk(pregnancy)
    if current is None:
        return None
    high = current.final_risk_level == RiskAssessment.LEVEL_HIGH
    return {
        "level": current.final_risk_level,
        "reason": plain_reason(current),
        "assessed_at": current.assessed_at,
        "contact_care_team": high,
        "contact_message": CONTACT_MESSAGE if high else None,
        "notice": RISK_NOTICE,
    }


def _band(pregnancy) -> dict:
    device = device_services.device_for_pregnancy(pregnancy)
    return {
        "device": MyDeviceSerializer(device).data if device else None,
        "open_notices": device_services.open_notices(device, pregnancy).count() if device else 0,
    }


def _today(pregnancy) -> dict:
    today = local_today(pregnancy)
    doses = [d for d in adherence.doses_for(pregnancy, today, today) if d.schedule.is_active]
    tz = resolve_location_tz(pregnancy.patient.location)
    upcoming = list(
        Appointment.objects.filter(pregnancy=pregnancy, status=Appointment.STATUS_BOOKED, ends_at__gte=timezone.now())
        .select_related("location", "staff__user")
        .order_by("starts_at")
    )
    todays = [a for a in upcoming if timezone.localtime(a.starts_at, tz).date() == today]
    plan = adherence.current_plan(pregnancy)
    done = {log.item_key: log.done for log in pregnancy.exercise_logs.filter(log_date=today)}
    return {
        "date": today,
        "medicines": [
            {
                "id": str(d.pk),
                "medication": d.schedule.medication.text,
                "slot": d.slot,
                "status": adherence.dose_state(d, today),
            }
            for d in doses
        ],
        "appointments_today": MyAppointmentSerializer(todays, many=True).data,
        "next_appointment": MyAppointmentSerializer(upcoming[0]).data if upcoming else None,
        "exercise": [{**item, "done": done.get(item["item_key"], False)} for item in adherence.exercise_items(plan)],
        "pending_lab_reviews": LabReview.objects.filter(pregnancy=pregnancy, status=LabReview.STATUS_PENDING).count(),
    }


def _ended_episode(request) -> dict | None:
    """Phase 18 (design C3): her last episode at her hospital when none is
    open -- discharged, so still enrolled there (before, a discharged woman
    looked "not enrolled")."""
    from momcare_platform.core.patients.models import Pregnancy  # noqa: PLC0415

    org_id = request.user.organization_id
    if org_id is None:
        return None
    last = (
        Pregnancy.objects.filter(patient__location__organization_id=org_id, patient__user=request.user)
        .exclude(status=Pregnancy.STATUS_ACTIVE)
        .order_by(F("discharged_at").desc(nulls_last=True), "-updated_at")
        .first()
    )
    if last is None:
        return None
    return {
        "id": str(last.pk),
        "status": last.status,
        "outcome_date": last.outcome_date,
        "discharged_at": last.discharged_at,
    }


def _next_contact(pregnancy, today, features) -> dict | None:
    """Her next check-up: the WHO antenatal schedule before the birth (while
    visits are on), the postnatal contacts after it (always: the episode)."""
    if pregnancy.phase == PHASE_POSTNATAL:
        rows = delivery.pnc_rows(pregnancy, pregnancy.birth, delivery.pnc_visits(pregnancy))
        return pnc_schedule.her_next_contact(rows, resolve_location_tz(pregnancy.patient.location))
    if not features["antenatal_visits"]:
        return None
    return anc_schedule.her_next_contact(
        visit_services.contact_rows(pregnancy, visit_services.anc_visits(pregnancy), today=today)
    )


class MyHomeView(HerView):
    def get(self, request):
        pregnancy = self.her_pregnancy()
        unread = _unread_notifications(request.user)
        if pregnancy is None:
            ended = _ended_episode(request)
            if ended is not None:
                return Response(
                    {
                        "enrolled": True,
                        "features": features_for(request.user.organization_id, for_app=True),
                        "pregnancy": None,
                        "active_pregnancy": None,
                        "last_episode": ended,
                        "unread_notifications": unread,
                        "message": "Your care episode at your hospital has ended.",
                    }
                )
            return Response(
                {
                    "enrolled": False,
                    "unread_notifications": unread,
                    "message": "Your hospital has not enrolled your pregnancy yet.",
                }
            )
        today = local_today(pregnancy)
        # Phase 18: after the birth her gestational age is frozen at the birth
        # (design X1) and her day after the birth is shown instead of a week.
        postnatal = pregnancy.phase == PHASE_POSTNATAL
        age = calculate_gestational_age(pregnancy.edd, pregnancy.delivered_on or today)
        week = age.weeks if age and not postnatal else None
        # Phase 16 (design A2): what her hospital has switched on, as her app
        # sees it (the global rollout switch too); a switched-off feature's
        # piece of the home screen is left out rather than shown and refused.
        features = features_for(request.user.organization_id, for_app=True)
        today_block = _today(pregnancy)
        if not features["appointments"]:
            today_block["appointments_today"], today_block["next_appointment"] = [], None
        if not features["lab_documents"]:
            today_block["pending_lab_reviews"] = None
        return Response(
            {
                "enrolled": True,
                "features": features,
                "pregnancy": {
                    "id": str(pregnancy.pk),
                    "edd": pregnancy.edd,
                    "gestational_age": str(age) if age else None,
                    "week": week,
                    "trimester": trimester_for(age) if not postnatal else None,
                    "phase": pregnancy.phase,
                    "delivered_at": pregnancy.delivered_at,
                    "postnatal_day": postnatal_day(pregnancy.delivered_on, today),
                },
                "latest_vitals": _latest_vitals(pregnancy),
                "risk": _risk(pregnancy),
                "band": _band(pregnancy),
                "today": today_block,
                # Phase 17 (design C1): her next WHO check-up, in plain words;
                # None when visits are switched off or nothing is left to plan.
                # Phase 18: after the birth, her next postnatal check-up.
                "next_contact": _next_contact(pregnancy, today, features),
                "unread_notifications": unread,
                "unread_instructions": PatientInstruction.objects.filter(
                    pregnancy=pregnancy, is_active=True, read_at__isnull=True
                ).count(),
                "profile": clinical_baseline(pregnancy.patient, pregnancy),
                # Pregnancy tips are weekly antenatal content: none after the birth.
                # Phase 20: with their published content overrides.
                "tips": guidance.tips_for_week(min(max(week, 1), 42)) if week is not None else [],
            }
        )
