"""Medicine adherence and exercise completion endpoints (Phase 8).

Web (hospital staff, scoped to the caller's hospital first):

- ``GET|PUT|DELETE /api/care-plans/{plan_id}/medications/{medication_id}/schedule/``
  -- when a care-plan medicine is taken. Writing is ``IsProvider``, like the
  medicine itself (only a provider writes medicines); any staff role reads.
- ``GET /api/pregnancies/{id}/medication-adherence/?from=&to=`` -- the
  compliance timeline (taken green / missed red), default the last 14 days.
- ``GET /api/pregnancies/{id}/exercise-logs/?from=&to=`` -- what she marked done.

Mobile (hers; enrolled pregnancy required, D18):

- ``GET /api/my-medicines/doses/?date=`` -- today's (or yesterday's) doses.
- ``POST /api/my-medicines/doses/{dose_id}/confirm/`` -- ``{"status": "taken"|"skipped"}``.
- ``GET /api/my-medicines/schedules/`` -- her running schedules (times in her
  location's zone, named in the body) so her app can set local reminders.
- ``GET /api/my-exercise/?date=`` -- this week's plan activities with done flags.
- ``POST /api/my-exercise/log/`` -- ``{"item_key", "done", "date"?}``.
"""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Q
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from momcare_platform.core.common.permissions import IsProvider
from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.modules.pregnancy.adherence import services
from momcare_platform.modules.pregnancy.adherence.api.serializers import (
    ConfirmDoseSerializer,
    ExerciseLogWriteSerializer,
    ScheduleSerializer,
    ScheduleWriteSerializer,
)
from momcare_platform.modules.pregnancy.adherence.models import ExerciseLog, MedicationDose, MedicationSchedule
from momcare_platform.modules.pregnancy.care_plans.models import CarePlanMedication
from momcare_platform.modules.pregnancy.shared import (
    ENROLMENT_REQUIRED,
    PREGNANCY_NOT_FOUND,
    HerView,
    StaffScopedView,
    as_uuid,
    local_today,
    parse_day,
)

MEDICATION_NOT_FOUND = {"detail": "Medication not found."}
SCHEDULE_NOT_FOUND = {"detail": "This medication has no schedule."}
DOSE_NOT_FOUND = {"detail": "Dose not found."}
DEFAULT_TIMELINE_DAYS = 14


def _range(request, today, *, default_days: int):
    """``?from=&to=`` (inclusive dates), default the last ``default_days``
    ending today, at most ``MAX_RANGE_DAYS``."""
    start, error = parse_day(request.query_params.get("from"), field="from")
    if error:
        return None, None, error
    end, error = parse_day(request.query_params.get("to"), field="to")
    if error:
        return None, None, error
    end = end or today
    start = start or end - timedelta(days=default_days - 1)
    if start > end:
        return None, None, Response({"from": ["Must be on or before 'to'."]}, status=status.HTTP_400_BAD_REQUEST)
    if (end - start).days + 1 > services.MAX_RANGE_DAYS:
        return (
            None,
            None,
            Response(
                {"from": [f"At most {services.MAX_RANGE_DAYS} days at once."]}, status=status.HTTP_400_BAD_REQUEST
            ),
        )
    return start, end, None


# ── Staff ─────────────────────────────────────────────────────────────────────


class MedicationScheduleView(StaffScopedView):
    organization_lookup = "care_plan__pregnancy__patient__location__organization"

    def get_permissions(self):
        if self.request.method in ("PUT", "DELETE"):
            return [IsAuthenticated(), IsProvider()]
        return super().get_permissions()

    def medication(self, plan_id, medication_id):
        plan_pk, med_pk = as_uuid(plan_id), as_uuid(medication_id)
        if plan_pk is None or med_pk is None:
            return None
        return (
            self.scope_to_organization(CarePlanMedication.objects.all())
            .filter(pk=med_pk, care_plan_id=plan_pk, is_active=True)
            .select_related("care_plan__pregnancy__patient__location", "care_plan__pregnancy__patient__organization")
            .first()
        )

    def get(self, request, plan_id, medication_id):
        medication = self.medication(plan_id, medication_id)
        if medication is None:
            return Response(MEDICATION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        schedule = MedicationSchedule.objects.filter(medication=medication).first()
        if schedule is None:
            return Response(SCHEDULE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(ScheduleSerializer(schedule).data)

    def put(self, request, plan_id, medication_id):
        medication = self.medication(plan_id, medication_id)
        if medication is None:
            return Response(MEDICATION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ScheduleWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        pregnancy = medication.care_plan.pregnancy
        today = local_today(pregnancy)
        existing = MedicationSchedule.objects.filter(medication=medication).first()
        # A stopped or ended schedule put back is a fresh start: kept, its old
        # start date would fill the stopped days with doses she was never
        # asked to take, read as missed, and flag her within the hour.
        running_from = (
            existing.start_date
            if existing is not None
            and existing.is_active
            and (existing.end_date is None or existing.end_date >= today)
            else None
        )
        running_until = existing.end_date if existing is not None and running_from is not None else None
        start = data.get("start_date") or running_from or today
        # A schedule cannot start in the past: days nobody was asked about
        # would show as missed doses she never had the chance to confirm.
        if start < today and start != running_from:
            return Response({"start_date": ["Cannot start in the past."]}, status=status.HTTP_400_BAD_REQUEST)
        end = data.get("end_date") if "end_date" in data else running_until
        if end is not None and end < start:
            return Response({"end_date": ["Must be on or after the start date."]}, status=status.HTTP_400_BAD_REQUEST)
        schedule = services.save_schedule(
            medication, times=data["times"], start_date=start, end_date=end, by=request.user
        )
        return Response(
            ScheduleSerializer(schedule).data, status=status.HTTP_200_OK if existing else status.HTTP_201_CREATED
        )

    def delete(self, request, plan_id, medication_id):
        medication = self.medication(plan_id, medication_id)
        if medication is None:
            return Response(MEDICATION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        schedule = MedicationSchedule.objects.filter(medication=medication, is_active=True).first()
        if schedule is None:
            return Response(SCHEDULE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        services.stop_schedule(schedule, by=request.user, reason=str(request.data.get("reason", ""))[:500])
        return Response(status=status.HTTP_204_NO_CONTENT)


class ComplianceTimelineView(StaffScopedView):
    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        start, end, error = _range(request, local_today(pregnancy), default_days=DEFAULT_TIMELINE_DAYS)
        if error:
            return error
        body = services.compliance_timeline(pregnancy, start, end)
        body["schedules"] = ScheduleSerializer(
            MedicationSchedule.objects.filter(pregnancy=pregnancy).select_related("medication"), many=True
        ).data
        return Response(body)


def _exercise_log_body(log: ExerciseLog) -> dict:
    return {
        "id": str(log.pk),
        "item_key": log.item_key,
        "label": log.label,
        "date": log.log_date,
        "done": log.done,
        "care_plan_id": str(log.care_plan_id),
        "updated_at": log.updated_at,
    }


class ExerciseLogListView(StaffScopedView):
    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        start, end, error = _range(request, local_today(pregnancy), default_days=DEFAULT_TIMELINE_DAYS)
        if error:
            return error
        logs = ExerciseLog.objects.filter(pregnancy=pregnancy, log_date__gte=start, log_date__lte=end).order_by(
            "-log_date", "item_key"
        )
        return Response(
            {
                "pregnancy_id": str(pregnancy.pk),
                "from": start,
                "to": end,
                "days_with_exercise": len({log.log_date for log in logs if log.done}),
                "logs": [_exercise_log_body(log) for log in logs],
            }
        )


# ── Hers ──────────────────────────────────────────────────────────────────────


def _my_dose_body(dose: MedicationDose, today) -> dict:
    return {
        "id": str(dose.pk),
        "medication": dose.schedule.medication.text,
        "date": dose.scheduled_date,
        "slot": dose.slot,
        "status": services.dose_state(dose, today),
        "confirmed_at": dose.confirmed_at,
    }


class MyDoseListView(HerView):
    def get(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        today = local_today(pregnancy)
        day, error = parse_day(request.query_params.get("date"), field="date")
        if error:
            return error
        day = day or today
        if not (today - timedelta(days=services.CONFIRM_WINDOW_DAYS) <= day <= today):
            return Response({"date": ["Only today or yesterday."]}, status=status.HTTP_400_BAD_REQUEST)
        doses = [d for d in services.doses_for(pregnancy, day, day) if d.schedule.is_active]
        return Response(
            {
                "date": day,
                "today": today,
                "doses": [_my_dose_body(d, today) for d in doses],
                "all_taken": bool(doses) and all(d.status == MedicationDose.STATUS_TAKEN for d in doses),
            }
        )


class MyScheduleListView(HerView):
    """Her medicine times, for reminders her phone schedules itself.

    Read-only, her active pregnancy only (enrolment required, like her
    doses). The slot times are wall-clock in her location's zone -- the zone
    her doses are generated in -- and the body names it. Only a running
    schedule: active and not ended before her today. Nothing staff-side
    (who wrote it, why it stopped) is sent.
    """

    def get(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        zone = resolve_location_tz(pregnancy.patient.location)
        today = local_today(pregnancy)
        schedules = (
            MedicationSchedule.objects.filter(
                organization_id=request.user.organization_id,
                pregnancy=pregnancy,
                pregnancy__patient__user=request.user,
                is_active=True,
                medication__is_active=True,
            )
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
            .select_related("medication")
            .order_by("start_date", "created_at", "id")
        )
        return Response(
            {
                "time_zone": zone.key,
                "today": today,
                "results": [
                    {
                        "id": str(schedule.pk),
                        "medicine": schedule.medication.text,
                        "times": sorted(schedule.times),
                        "start_date": schedule.start_date,
                        "end_date": schedule.end_date,
                    }
                    for schedule in schedules
                ],
            }
        )


class MyDoseConfirmView(HerView):
    def post(self, request, dose_id):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        pk = as_uuid(dose_id)
        dose = (
            MedicationDose.objects.select_for_update()
            .filter(pk=pk, pregnancy=pregnancy)
            .select_related("schedule__medication", "pregnancy__patient__location")
            .first()
            if pk
            else None
        )
        if dose is None:
            return Response(DOSE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = ConfirmDoseSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            dose = services.confirm_dose(dose, status=serializer.validated_data["status"], by=request.user)
        except services.AdherenceError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(_my_dose_body(dose, local_today(pregnancy)))


class MyExerciseView(HerView):
    def get(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        today = local_today(pregnancy)
        day, error = parse_day(request.query_params.get("date"), field="date")
        if error:
            return error
        day = day or today
        plan = services.current_plan(pregnancy)
        done = {log.item_key: log.done for log in ExerciseLog.objects.filter(pregnancy=pregnancy, log_date=day)}
        items = services.exercise_items(plan)
        return Response(
            {
                "date": day,
                "care_plan_id": str(plan.pk) if plan else None,
                "items": [{**item, "done": done.get(item["item_key"], False)} for item in items],
            }
        )


class MyExerciseLogView(HerView):
    def post(self, request):
        pregnancy = self.her_pregnancy()
        if pregnancy is None:
            return Response(ENROLMENT_REQUIRED, status=status.HTTP_403_FORBIDDEN)
        serializer = ExerciseLogWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        today = local_today(pregnancy)
        day = data.get("date") or today
        if not (today - timedelta(days=1) <= day <= today):
            return Response({"date": ["Only today or yesterday."]}, status=status.HTTP_400_BAD_REQUEST)
        plan = services.current_plan(pregnancy)
        item = next((i for i in services.exercise_items(plan) if i["item_key"] == data["item_key"]), None)
        if item is None:
            return Response(
                {"item_key": ["Not an activity in your current exercise plan."]}, status=status.HTTP_400_BAD_REQUEST
            )
        log = services.log_exercise(
            pregnancy, plan, item_key=item["item_key"], label=item["text"], day=day, done=data["done"], by=request.user
        )
        return Response(_exercise_log_body(log))
