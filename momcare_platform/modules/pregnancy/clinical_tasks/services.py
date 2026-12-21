"""Tasks and shift handovers (Phase 17, design C7).

Reach, decided here once for every view:

- **tasks**: the hospital administrator sees every task of the hospital; a
  location-scoped role (provider, nurse, care manager) sees the tasks at its
  own branches, plus any task assigned to it or written by it.
- **handovers**: a draft is its author's alone; a submitted handover is seen
  across its branch (same rule as tasks), by its recipient and by its author.

Nothing here raises an alert or sends an email: a task is a work item, not an
alert (no ladder). The assignee and the handover's recipient are told in-app.
"""

from __future__ import annotations

from types import SimpleNamespace

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from momcare_platform.core.common.permissions import user_role_code
from momcare_platform.core.common.scoping import (
    LOCATION_SCOPED_ROLE_CODES,
    sees_all_locations_in_org,
    user_location_ids,
)
from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.locations.models import Location
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask, HandoverItem, ShiftHandover

MAX_HANDOVER_ITEMS = 200
MAX_TASK_IDS_PER_ITEM = 20


class TaskError(Exception):
    def __init__(self, message: str, *, code: str, status: int = 400, field: str | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field


# ── Reach ────────────────────────────────────────────────────────────────────


def _location_q(user, path: str = "location_id") -> Q | None:
    """None = the whole hospital; else the branches this account covers."""
    if sees_all_locations_in_org(user):
        return None
    if user_role_code(user) in LOCATION_SCOPED_ROLE_CODES:
        return Q(**{f"{path}__in": user_location_ids(user)})
    return Q(pk__in=[])


def visible_tasks(queryset, user):
    org_id = user.organization_id
    if org_id is None:
        return queryset.none()
    queryset = queryset.filter(organization_id=org_id)
    location_q = _location_q(user)
    if location_q is None:
        return queryset
    mine = location_q | Q(created_by=user)
    staff = getattr(user, "staff", None)
    if staff is not None:
        mine |= Q(assigned_to=staff)
    return queryset.filter(mine)


def visible_handovers(queryset, user):
    org_id = user.organization_id
    staff = getattr(user, "staff", None)
    if org_id is None:
        return queryset.none()
    queryset = queryset.filter(organization_id=org_id)
    own = Q(from_staff=staff) if staff is not None else Q(pk__in=[])
    submitted = ~Q(status=ShiftHandover.STATUS_DRAFT)
    location_q = _location_q(user)
    if location_q is not None:
        # Never start from an empty Q(): ``Q() | x`` is just ``x``, which would
        # narrow the whole-hospital reader to their own handovers.
        shared = location_q
        if staff is not None:
            shared |= Q(to_staff=staff) | Q(from_staff=staff)
        submitted &= shared
    return queryset.filter((Q(status=ShiftHandover.STATUS_DRAFT) & own) | submitted)


def allowed_location(user, location_id) -> Location | None:
    """One of this hospital's active branches that this account covers."""
    if location_id is None or user.organization_id is None:
        return None
    queryset = Location.objects.filter(pk=location_id, organization_id=user.organization_id, is_active=True)
    location_q = _location_q(user, "pk")
    if location_q is not None:
        queryset = queryset.filter(location_q)
    return queryset.first()


def _assignee_users(staff) -> list:
    # A deactivated staff record too (review batch 47): deactivating staff
    # leaves the User active, so their feed kept receiving notices.
    return [staff.user] if staff is not None and staff.is_active and staff.user.is_active else []


# ── Tasks ────────────────────────────────────────────────────────────────────


def _tell_assignee(task: ClinicalTask, *, by) -> None:
    if task.assigned_to is None or task.assigned_to.user_id == by.pk:
        return
    # Her ward's clock, not the server's UTC: "due 04:00" was 09:00 in Karachi.
    where = task.location or SimpleNamespace(timezone=None, organization=task.organization)
    due = f", due {timezone.localtime(task.due_at, resolve_location_tz(where)):%d %b %H:%M}" if task.due_at else ""
    notify(
        _assignee_users(task.assigned_to),
        notification_type=Notification.TYPE_TASK_ASSIGNED,
        text=f"Task for you ({task.get_priority_display().lower()}{due}): {task.title}",
        target_kind=Notification.TARGET_TASK,
        target_id=task.pk,
    )


def create_task(
    *,
    organization_id,
    location,
    title: str,
    created_by,
    patient=None,
    pregnancy=None,
    detail: str = "",
    priority: str = ClinicalTask.PRIORITY_ROUTINE,
    due_at=None,
    assigned_to=None,
    source: str = ClinicalTask.SOURCE_MANUAL,
    source_id=None,
    source_code: str = "",
) -> ClinicalTask:
    with transaction.atomic():
        task = ClinicalTask.objects.create(
            organization_id=organization_id,
            location=location,
            patient=patient,
            pregnancy=pregnancy,
            patient_name=patient.full_name if patient is not None else "",
            title=title,
            detail=detail,
            priority=priority,
            due_at=due_at,
            assigned_to=assigned_to,
            created_by=created_by,
            source=source,
            source_id=source_id,
            source_code=source_code,
        )
        _tell_assignee(task, by=created_by)
    return task


EDITABLE_TASK_FIELDS = ("title", "detail", "priority", "due_at", "assigned_to")


def _refuse_unless_open(task: ClinicalTask) -> None:
    if not task.is_open:
        raise TaskError(f"This task is already {task.status}.", code="task_closed", status=409)


def update_task(task: ClinicalTask, changes: dict, *, by) -> ClinicalTask:
    with transaction.atomic():
        locked = ClinicalTask.objects.select_for_update().get(pk=task.pk)
        _refuse_unless_open(locked)
        reassigned = "assigned_to" in changes and changes["assigned_to"] != locked.assigned_to
        fields = []
        for field in EDITABLE_TASK_FIELDS:
            if field in changes:
                setattr(locked, field, changes[field])
                fields.append(field)
        if fields:
            locked.save(update_fields=[*fields, "updated_at"])
        if reassigned:
            _tell_assignee(locked, by=by)
    return locked


def complete_task(task: ClinicalTask, *, by, note: str = "") -> ClinicalTask:
    with transaction.atomic():
        locked = ClinicalTask.objects.select_for_update().get(pk=task.pk)
        _refuse_unless_open(locked)
        locked.status = ClinicalTask.STATUS_DONE
        locked.completed_at = timezone.now()
        locked.completed_by = by
        locked.completion_note = note
        locked.save(update_fields=["status", "completed_at", "completed_by", "completion_note", "updated_at"])
        if locked.source == ClinicalTask.SOURCE_MESSAGE:
            # Her messages' task (care messaging): done here = her open
            # messages handled, in the same transaction.
            from momcare_platform.modules.pregnancy.messaging.services import handled_by_task  # noqa: PLC0415

            handled_by_task(locked, by=by, note=note)
    return locked


def cancel_task(task: ClinicalTask, *, by, reason: str) -> ClinicalTask:
    with transaction.atomic():
        locked = ClinicalTask.objects.select_for_update().get(pk=task.pk)
        _refuse_unless_open(locked)
        if locked.source == ClinicalTask.SOURCE_MESSAGE:
            # Her message is owned work: answered or handled, never dropped.
            raise TaskError(
                "Her messages cannot be cancelled: reply, mark them handled, or complete the task.",
                code="message_task",
                status=409,
            )
        locked.status = ClinicalTask.STATUS_CANCELLED
        locked.cancelled_at = timezone.now()
        locked.cancelled_by = by
        locked.cancel_reason = reason[:500]
        locked.save(update_fields=["status", "cancelled_at", "cancelled_by", "cancel_reason", "updated_at"])
    return locked


def cancel_open_tasks_for_transfer(patient, *, sender_id, receiver_name: str) -> int:
    """A transfer's acceptance (design 4.2): her open tasks at the sender are
    cancelled -- they are the sender's staff work, and she is no longer theirs.
    Runs inside the acceptance's transaction (under its bypass)."""
    return ClinicalTask.objects.filter(
        patient=patient, organization_id=sender_id, status=ClinicalTask.STATUS_OPEN
    ).update(
        status=ClinicalTask.STATUS_CANCELLED,
        cancelled_at=timezone.now(),
        cancel_reason=f"Cancelled: she was transferred to {receiver_name}."[:500],
        updated_at=timezone.now(),
    )


# ── Handovers ────────────────────────────────────────────────────────────────


def _refuse_unless_draft(handover: ShiftHandover) -> None:
    if not handover.is_draft:
        raise TaskError(
            "A submitted handover cannot be changed; write a new one.", code="handover_submitted", status=409
        )


def _write_items(handover: ShiftHandover, items: list[dict]) -> None:
    rows = [
        HandoverItem(
            organization_id=handover.organization_id,
            handover=handover,
            patient=item["patient"],
            patient_name=item["patient"].full_name,
            position=position,
            situation=item.get("situation", ""),
            background=item.get("background", ""),
            assessment=item.get("assessment", ""),
            recommendation=item.get("recommendation", ""),
            task_ids=[str(pk) for pk in item.get("task_ids", [])],
        )
        for position, item in enumerate(items)
    ]
    HandoverItem.objects.bulk_create(rows)


def create_handover(*, organization_id, location, from_staff, data: dict, items: list[dict]) -> ShiftHandover:
    with transaction.atomic():
        handover = ShiftHandover.objects.create(
            organization_id=organization_id,
            location=location,
            from_staff=from_staff,
            to_staff=data.get("to_staff"),
            shift_start=data["shift_start"],
            shift_end=data["shift_end"],
            note=data.get("note", ""),
        )
        _write_items(handover, items)
    return handover


def update_handover(handover: ShiftHandover, data: dict, items: list[dict] | None) -> ShiftHandover:
    with transaction.atomic():
        locked = ShiftHandover.objects.select_for_update().get(pk=handover.pk)
        _refuse_unless_draft(locked)
        fields = []
        for field in ("to_staff", "shift_start", "shift_end", "note"):
            if field in data:
                setattr(locked, field, data[field])
                fields.append(field)
        if locked.shift_end <= locked.shift_start:
            raise TaskError("The shift must end after it starts.", code="bad_shift", field="shift_end")
        if fields:
            locked.save(update_fields=[*fields, "updated_at"])
        if items is not None:
            # The draft's list is replaced as a whole (the form sends it all).
            HandoverItem.objects.filter(handover=locked).delete()
            _write_items(locked, items)
    return locked


def submit_handover(handover: ShiftHandover, *, by) -> ShiftHandover:
    with transaction.atomic():
        locked = ShiftHandover.objects.select_for_update().get(pk=handover.pk)
        _refuse_unless_draft(locked)
        if locked.to_staff is not None and not locked.to_staff.is_active:
            # Nobody else could ever acknowledge it (review batch 47).
            raise TaskError(
                "The person this handover is addressed to is no longer active. Address it to someone else, "
                "or to the branch.",
                code="recipient_inactive",
                status=409,
            )
        locked.status = ShiftHandover.STATUS_SUBMITTED
        locked.submitted_at = timezone.now()
        locked.save(update_fields=["status", "submitted_at", "updated_at"])
        if locked.to_staff is not None and locked.to_staff.user_id != by.pk:
            count = HandoverItem.objects.filter(handover=locked).count()
            notify(
                _assignee_users(locked.to_staff),
                notification_type=Notification.TYPE_HANDOVER_RECEIVED,
                text=f"Shift handover from {by.get_full_name() or by.email}: {count} patient(s).",
                target_kind=Notification.TARGET_HANDOVER,
                target_id=locked.pk,
            )
    return locked


def acknowledge_handover(handover: ShiftHandover, *, by) -> ShiftHandover:
    with transaction.atomic():
        locked = ShiftHandover.objects.select_for_update().get(pk=handover.pk)
        if locked.status != ShiftHandover.STATUS_SUBMITTED:
            raise TaskError(
                "Only a submitted handover can be acknowledged.", code="handover_not_submitted", status=409
            )
        staff = getattr(by, "staff", None)
        # Addressed to someone deactivated since it was submitted: anyone
        # who can read it but its author may acknowledge it (review batch 47),
        # else it stayed "submitted" for ever.
        to_staff_active = locked.to_staff is not None and locked.to_staff.is_active
        if not to_staff_active and staff is not None and staff.pk == locked.from_staff_id:
            raise TaskError("The author cannot acknowledge their own handover.", code="own_handover", status=403)
        if to_staff_active:
            if staff is None or staff.pk != locked.to_staff_id:
                raise TaskError("This handover is addressed to someone else.", code="not_recipient", status=403)
        elif staff is not None and staff.pk == locked.from_staff_id:
            raise TaskError("The author cannot acknowledge their own handover.", code="own_handover", status=403)
        locked.status = ShiftHandover.STATUS_ACKNOWLEDGED
        locked.acknowledged_by = by
        locked.acknowledged_at = timezone.now()
        locked.save(update_fields=["status", "acknowledged_by", "acknowledged_at", "updated_at"])
    return locked
