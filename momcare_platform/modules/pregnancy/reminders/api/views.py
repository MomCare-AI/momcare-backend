"""Clinical reminders (Phase 17, design C5). Feature key ``clinical_reminders``.

- ``GET  /api/pregnancies/{id}/reminders/`` -- hospital staff: every reminder
  with its state, window, context (possible evidence, risk factors, doses), the
  current action, its history and the open task made from it;
- ``POST /api/pregnancies/{id}/reminders/{code}/actions/`` -- clinicians: what
  was done (done / not_indicated / declined / deferred);
- ``POST /api/pregnancies/{id}/reminders/{code}/task/`` -- clinicians: turn it
  into a task (needs ``clinical_tasks`` too).

Scoped to the caller's hospital before every lookup: another hospital's
pregnancy is a 404. Nothing here creates a medicine, an order or an alert.
"""

from __future__ import annotations

from django.db import IntegrityError, transaction
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from momcare_platform.core.common.gating import FeatureGatedView, feature_enabled, require_feature
from momcare_platform.core.common.permissions import IsClinician
from momcare_platform.modules.pregnancy.clinical_tasks import services as task_services
from momcare_platform.modules.pregnancy.clinical_tasks.api.serializers import ReminderTaskSerializer, task_payload
from momcare_platform.modules.pregnancy.clinical_tasks.api.views import hospital_staff_member, with_relations
from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask
from momcare_platform.modules.pregnancy.labs.models import LabResult
from momcare_platform.modules.pregnancy.reminders import catalogue, services
from momcare_platform.modules.pregnancy.shared import PREGNANCY_NOT_FOUND, StaffScopedView, local_today

FEATURE = "clinical_reminders"
NOTE_MAX = 1000
UNKNOWN_REMINDER = {"detail": "Unknown reminder.", "codes": list(catalogue.BY_CODE)}


class ReminderActionSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=catalogue.ACTION_CHOICES)
    done_on = serializers.DateField(required=False, allow_null=True)
    deferred_until = serializers.DateField(required=False, allow_null=True)
    dose_number = serializers.IntegerField(
        required=False, allow_null=True, min_value=1, max_value=catalogue.MAX_DOSE_NUMBER
    )
    next_due_on = serializers.DateField(required=False, allow_null=True)
    lab_result = serializers.UUIDField(required=False, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True, max_length=NOTE_MAX)

    def to_internal_value(self, data):
        if hasattr(data, "keys"):
            unknown = sorted(set(data) - set(self.fields))
            if unknown:
                raise serializers.ValidationError({key: ["Unknown field."] for key in unknown})
        return super().to_internal_value(data)

    def validate(self, attrs):
        spec = self.context["spec"]
        today = self.context["today"]
        action = attrs["action"]
        errors: dict[str, list[str]] = {}
        done = action == catalogue.ACTION_DONE
        if attrs.get("done_on") is not None:
            if not done:
                errors["done_on"] = ["Only a 'done' action has a date done."]
            elif attrs["done_on"] > today:
                errors["done_on"] = ["It cannot be done in the future."]
        if action == catalogue.ACTION_DEFERRED:
            if attrs.get("deferred_until") is None:
                errors["deferred_until"] = ["Say until when it is deferred."]
            elif attrs["deferred_until"] <= today:
                errors["deferred_until"] = ["A deferral ends in the future."]
        elif attrs.get("deferred_until") is not None:
            errors["deferred_until"] = ["Only a 'deferred' action has a date to come back to it."]
        if spec.allows_dose and done:
            if attrs.get("dose_number") is None:
                errors["dose_number"] = ["Say which dose of the series was given (1-5)."]
            next_due, done_on = attrs.get("next_due_on"), attrs.get("done_on") or today
            if next_due is not None and next_due <= done_on:
                errors["next_due_on"] = ["The next dose comes after this one."]
        else:
            for field in ("dose_number", "next_due_on"):
                if attrs.get(field) is not None:
                    errors[field] = ["Only a tetanus dose that was given has a dose number and next dose date."]
        if attrs.get("lab_result") is not None and not spec.allows_lab_result:
            errors["lab_result"] = ["Only the GDM screen takes a lab result as evidence."]
        if action == catalogue.ACTION_NOT_INDICATED and not (attrs.get("note") or "").strip():
            errors["note"] = ["Say why it is not indicated."]
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class ReminderBase(FeatureGatedView, StaffScopedView):
    feature_key = FEATURE
    organization_lookup = "organization"

    def spec_or_none(self, code):
        return catalogue.BY_CODE.get(code)


class PregnancyReminderListView(ReminderBase):
    def get(self, request, pregnancy_id):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(
            services.reminders_for(
                pregnancy,
                today=local_today(pregnancy),
                organization_id=request.user.organization_id,
                screening_details=IsClinician().has_permission(request, self)
                and feature_enabled("mental_health_screening", request.user.organization_id),
            )
        )


class ReminderActionView(ReminderBase):
    permission_classes = [IsAuthenticated, IsClinician]

    def post(self, request, pregnancy_id, code):
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        spec = self.spec_or_none(code)
        if spec is None:
            return Response(UNKNOWN_REMINDER, status=status.HTTP_404_NOT_FOUND)
        # Her hospital's date: on the server's UTC date a dose given at 01:00 in
        # Karachi was refused as "in the future" until 05:00.
        today = local_today(pregnancy)
        serializer = ReminderActionSerializer(data=request.data, context={"spec": spec, "today": today})
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        if data.get("lab_result"):
            # Hers, at this hospital, a glucose value -- looked up in scope.
            lab = LabResult.objects.filter(
                pk=data["lab_result"],
                organization_id=request.user.organization_id,
                pregnancy=pregnancy,
                analyte__in=catalogue.GLUCOSE_ANALYTES,
            ).first()
            if lab is None:
                return Response(
                    {"lab_result": ["No glucose result of hers for this pregnancy."], "code": "lab_result_not_found"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            data["lab_result"] = lab
        try:
            services.record_action(pregnancy, spec, data, by=request.user, today=today)
        except services.ReminderError as exc:
            body: dict[str, object] = {"detail": str(exc), "code": exc.code}
            if exc.field:
                body[exc.field] = [str(exc)]
            return Response(body, status=exc.status)
        rows = services.actions_by_code(pregnancy, request.user.organization_id).get(spec.code, [])
        return Response(
            services.reminder_payload(
                spec,
                pregnancy,
                rows,
                today=today,
                organization_id=request.user.organization_id,
                open_task=services.open_tasks_by_code(pregnancy).get(spec.code),
            ),
            status=status.HTTP_201_CREATED,
        )


class ReminderTaskView(ReminderBase):
    """Turn a reminder into a task for a named person (or the branch)."""

    permission_classes = [IsAuthenticated, IsClinician]

    def post(self, request, pregnancy_id, code):
        require_feature("clinical_tasks", request.user.organization_id)
        pregnancy = self.scoped_pregnancy(pregnancy_id)
        if pregnancy is None:
            return Response(PREGNANCY_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        spec = self.spec_or_none(code)
        if spec is None:
            return Response(UNKNOWN_REMINDER, status=status.HTTP_404_NOT_FOUND)
        if not pregnancy.is_active:
            return Response(
                {"detail": "The pregnancy has ended.", "code": "pregnancy_not_active"}, status=status.HTTP_409_CONFLICT
            )
        if services.antenatal_after_birth(spec, pregnancy):
            return Response(
                {"detail": services.POSTNATAL_REFUSAL, "code": "postnatal_phase"}, status=status.HTTP_409_CONFLICT
            )
        serializer = ReminderTaskSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        assignee = None
        if data.get("assigned_to"):
            assignee = hospital_staff_member(request.user.organization_id, data["assigned_to"])
            if assignee is None:
                return Response(
                    {"assigned_to": ["No such active staff member at your hospital."], "code": "staff_not_found"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        existing = services.open_tasks_by_code(pregnancy).get(spec.code)
        if existing is not None:
            return Response(
                {"detail": "This reminder already has an open task.", "code": "task_exists", "task": existing},
                status=status.HTTP_409_CONFLICT,
            )
        patient = pregnancy.patient
        location = task_services.allowed_location(request.user, patient.location_id)
        if location is None:
            # The task inbox's own reach rule (POST /api/tasks/ refuses this).
            return Response(
                {"detail": "Her branch is not one you cover.", "code": "location_required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            with transaction.atomic():
                task = task_services.create_task(
                    organization_id=request.user.organization_id,
                    location=location,
                    patient=patient,
                    pregnancy=pregnancy,
                    title=spec.label,
                    detail=data.get("detail") or spec.purpose,
                    priority=data.get("priority", ClinicalTask.PRIORITY_ROUTINE),
                    due_at=data.get("due_at"),
                    assigned_to=assignee,
                    created_by=request.user,
                    source=ClinicalTask.SOURCE_REMINDER,
                    source_code=spec.code,
                )
        except IntegrityError:  # a second tap at the same moment (one open task per reminder)
            return Response(
                {"detail": "This reminder already has an open task.", "code": "task_exists"},
                status=status.HTTP_409_CONFLICT,
            )
        task = with_relations(ClinicalTask.objects.filter(pk=task.pk), request.user.organization_id).get()
        return Response(task_payload(task), status=status.HTTP_201_CREATED)
