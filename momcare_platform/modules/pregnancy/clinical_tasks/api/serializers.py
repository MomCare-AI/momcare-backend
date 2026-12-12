"""Task and handover input (strict: unknown keys refused) and payloads."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.utils import timezone
from rest_framework import serializers

from momcare_platform.core.common.people import related_or_none
from momcare_platform.core.common.validators import validate_plausible_moment
from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask, ShiftHandover
from momcare_platform.modules.pregnancy.clinical_tasks.services import MAX_HANDOVER_ITEMS, MAX_TASK_IDS_PER_ITEM

TEXT_MAX = 2000
NOTE_MAX = 1000
DUE_SKEW = timedelta(minutes=5)
MAX_SHIFT = timedelta(hours=24)


class StrictSerializer(serializers.Serializer):
    """Unknown keys are refused (a misspelt field must not vanish silently),
    nested items included."""

    def to_internal_value(self, data):
        if hasattr(data, "keys"):
            unknown = sorted(set(data) - set(self.fields))
            if unknown:
                raise serializers.ValidationError({key: ["Unknown field."] for key in unknown})
        return super().to_internal_value(data)


def _future(value):
    if value is not None and value < timezone.now() - DUE_SKEW:
        raise serializers.ValidationError("A due time cannot be in the past.")
    return value


class TaskFieldsSerializer(StrictSerializer):
    title = serializers.CharField(max_length=200, required=False)
    detail = serializers.CharField(max_length=TEXT_MAX, required=False, allow_blank=True)
    priority = serializers.ChoiceField(choices=ClinicalTask.PRIORITY_CHOICES, required=False)
    due_at = serializers.DateTimeField(
        required=False, allow_null=True, validators=[_future, validate_plausible_moment]
    )
    assigned_to = serializers.UUIDField(required=False, allow_null=True)


class TaskCreateSerializer(TaskFieldsSerializer):
    title = serializers.CharField(max_length=200)
    patient = serializers.UUIDField(required=False, allow_null=True)
    pregnancy = serializers.UUIDField(required=False, allow_null=True)
    location = serializers.UUIDField(required=False, allow_null=True)


class TaskUpdateSerializer(TaskFieldsSerializer):
    def validate(self, attrs):
        attrs = super().validate(attrs)
        if not attrs:
            raise serializers.ValidationError("Send at least one field to change.")
        return attrs


class TaskCompleteSerializer(StrictSerializer):
    note = serializers.CharField(max_length=NOTE_MAX, required=False, allow_blank=True)


class TaskCancelSerializer(StrictSerializer):
    reason = serializers.CharField(max_length=500)


class ReminderTaskSerializer(StrictSerializer):
    """``POST /api/pregnancies/{id}/reminders/{code}/task/``: the task's own
    fields; title, patient and location come from the reminder and her record."""

    detail = serializers.CharField(max_length=TEXT_MAX, required=False, allow_blank=True)
    priority = serializers.ChoiceField(choices=ClinicalTask.PRIORITY_CHOICES, required=False)
    due_at = serializers.DateTimeField(
        required=False, allow_null=True, validators=[_future, validate_plausible_moment]
    )
    assigned_to = serializers.UUIDField(required=False, allow_null=True)


class HandoverItemSerializer(StrictSerializer):
    patient = serializers.UUIDField()
    situation = serializers.CharField(max_length=TEXT_MAX, required=False, allow_blank=True)
    background = serializers.CharField(max_length=TEXT_MAX, required=False, allow_blank=True)
    assessment = serializers.CharField(max_length=TEXT_MAX, required=False, allow_blank=True)
    recommendation = serializers.CharField(max_length=TEXT_MAX, required=False, allow_blank=True)
    task_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, max_length=MAX_TASK_IDS_PER_ITEM, default=list
    )

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if not any(attrs.get(f) for f in ("situation", "background", "assessment", "recommendation")):
            raise serializers.ValidationError(
                "Write at least one of situation, background, assessment, recommendation."
            )
        return attrs


class HandoverFieldsSerializer(StrictSerializer):
    to_staff = serializers.UUIDField(required=False, allow_null=True)
    shift_start = serializers.DateTimeField(required=False, validators=[validate_plausible_moment])
    shift_end = serializers.DateTimeField(required=False, validators=[validate_plausible_moment])
    note = serializers.CharField(max_length=TEXT_MAX, required=False, allow_blank=True)
    items = HandoverItemSerializer(many=True, required=False, max_length=MAX_HANDOVER_ITEMS)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = self.context.get("instance")
        start = attrs.get("shift_start", getattr(instance, "shift_start", None))
        end = attrs.get("shift_end", getattr(instance, "shift_end", None))
        if start is not None and end is not None:
            if end <= start:
                raise serializers.ValidationError({"shift_end": ["The shift must end after it starts."]})
            if end - start > MAX_SHIFT:
                raise serializers.ValidationError({"shift_end": ["A shift is at most 24 hours."]})
        if end is not None and end > timezone.now() + MAX_SHIFT:
            raise serializers.ValidationError({"shift_end": ["The shift ends more than a day from now."]})
        patients = [str(item["patient"]) for item in attrs.get("items") or []]
        if len(patients) != len(set(patients)):
            raise serializers.ValidationError({"items": ["Each patient appears once in a handover."]})
        return attrs


class HandoverCreateSerializer(HandoverFieldsSerializer):
    location = serializers.UUIDField()
    shift_start = serializers.DateTimeField(validators=[validate_plausible_moment])
    shift_end = serializers.DateTimeField(validators=[validate_plausible_moment])


class HandoverUpdateSerializer(HandoverFieldsSerializer):
    def validate(self, attrs):
        attrs = super().validate(attrs)
        if not attrs:
            raise serializers.ValidationError("Send at least one field to change.")
        return attrs


# ── Payloads ─────────────────────────────────────────────────────────────────


def person(user) -> dict | None:
    return None if user is None else {"id": str(user.pk), "name": user.get_full_name() or user.email}


def staff_ref(staff) -> dict | None:
    if staff is None:
        return None
    user = staff.user
    return {"staff_id": str(staff.pk), "user_id": str(user.pk), "name": user.get_full_name() or user.email}


def patient_ref(row) -> dict | None:
    """The patient on a task or item. After a transfer her live record is the
    receiver's: the copied name stands in (never a join across the boundary)."""
    if row.patient_id is None:
        return None
    patient = related_or_none(row, "patient")
    if patient is None:
        return {"id": str(row.patient_id), "name": row.patient_name, "mrn": None, "on_this_record": False}
    return {"id": str(patient.pk), "name": patient.full_name, "mrn": patient.mrn, "on_this_record": True}


def task_payload(task: ClinicalTask) -> dict:
    location = related_or_none(task, "location")
    now = timezone.now()
    return {
        "id": str(task.pk),
        "title": task.title,
        "detail": task.detail,
        "priority": task.priority,
        "status": task.status,
        "due_at": task.due_at,
        "is_overdue": bool(task.is_open and task.due_at is not None and task.due_at < now),
        "location": {"id": str(location.pk), "name": location.name} if location else None,
        "patient": patient_ref(task),
        "pregnancy_id": str(task.pregnancy_id) if task.pregnancy_id else None,
        "assigned_to": staff_ref(related_or_none(task, "assigned_to")),
        "created_by": person(related_or_none(task, "created_by")),
        "source": task.source,
        "source_id": str(task.source_id) if task.source_id else None,
        "source_code": task.source_code or None,
        "completed_at": task.completed_at,
        "completed_by": person(related_or_none(task, "completed_by")),
        "completion_note": task.completion_note,
        "cancelled_at": task.cancelled_at,
        "cancelled_by": person(related_or_none(task, "cancelled_by")),
        "cancel_reason": task.cancel_reason,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
    }


def handover_payload(handover: ShiftHandover, *, items=None, tasks_by_id=None) -> dict:
    location = related_or_none(handover, "location")
    body: dict[str, Any] = {
        "id": str(handover.pk),
        "status": handover.status,
        "location": {"id": str(location.pk), "name": location.name} if location else None,
        "from_staff": staff_ref(related_or_none(handover, "from_staff")),
        "to_staff": staff_ref(related_or_none(handover, "to_staff")),
        "shift_start": handover.shift_start,
        "shift_end": handover.shift_end,
        "note": handover.note,
        "submitted_at": handover.submitted_at,
        "acknowledged_by": person(related_or_none(handover, "acknowledged_by")),
        "acknowledged_at": handover.acknowledged_at,
        "created_at": handover.created_at,
        "updated_at": handover.updated_at,
    }
    if items is None:
        body["item_count"] = getattr(handover, "item_count", None)
        return body
    tasks_by_id = tasks_by_id or {}
    body["items"] = [
        {
            "id": str(item.pk),
            "patient": patient_ref(item),
            "situation": item.situation,
            "background": item.background,
            "assessment": item.assessment,
            "recommendation": item.recommendation,
            # Only the tasks this reader can see; the ids stay on the item.
            "tasks": [
                {"id": str(t.pk), "title": t.title, "status": t.status, "priority": t.priority, "due_at": t.due_at}
                for pk in item.task_ids
                if (t := tasks_by_id.get(pk)) is not None
            ],
            "task_ids": item.task_ids,
        }
        for item in items
    ]
    body["item_count"] = len(items)
    return body
