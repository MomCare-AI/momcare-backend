"""Her messages and her care team's replies (docs/design/2026-12-21-care-messaging-design.md).

Every message of hers is **owned work**: it opens (or joins) the one open
``ClinicalTask`` of her conversation (``source="message"``, a partial unique
index keeps it one per woman), assigned to her pregnancy's care manager, else
provider, else nurse, else nobody -- then her hospital's administrators see it
in the inbox and are the ones told. The task is due 24 hours after her oldest
open message. A reply, "handled", or completing the task in the task inbox
closes every open message and the task together.

Danger words (``assistant/screening.py``, imported, never copied) make a
message urgent: her whole care team is told at once, in-app. **No Alert is
raised here** -- the alert ladder comes only from her danger-sign report or
SOS; her app is told to show that card instead.

**No message text ever leaves this table**: notifications name who and that a
message waits; the task's title and detail are fixed words; nothing is logged.
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Min, Q
from django.utils import timezone

from momcare_platform.core.common import sync
from momcare_platform.core.common.permissions import user_role_code
from momcare_platform.core.common.scoping import (
    LOCATION_SCOPED_ROLE_CODES,
    sees_all_locations_in_org,
    user_location_ids,
)
from momcare_platform.core.notifications import recipients
from momcare_platform.core.notifications.channels import IN_APP, PUSH, notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.modules.pregnancy.assistant import screening
from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask
from momcare_platform.modules.pregnancy.messaging.models import CareMessage
from momcare_platform.modules.pregnancy.symptoms import catalogue

REPLY_TARGET_HOURS = 24
FEATURE = "care_messages"
TASK_CODE = "care_message"
STAFF_ROLES = (
    settings.ROLE_HOSPITAL_ADMIN,
    settings.ROLE_PROVIDER,
    settings.ROLE_NURSE,
    settings.ROLE_CARE_MANAGER,
)


class MessagingError(Exception):
    def __init__(self, message: str, *, code: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


# ── Reach ────────────────────────────────────────────────────────────────────


def reachable_patients(user):
    """The patients whose conversation this staff account may read and answer.

    The hospital administrator: every patient of the hospital. A provider,
    nurse or care manager: patients at their own branches, plus any woman
    whose active pregnancy has them on its care team or whose open message
    task is assigned to them. Anyone else: none. Always this hospital's own
    patients (her row moves on a transfer: the sender no longer reaches her).
    """
    org_id = user.organization_id
    if org_id is None or user_role_code(user) not in STAFF_ROLES:
        return Patient.objects.none()
    patients = Patient.objects.filter(organization_id=org_id, location__organization_id=org_id)
    if sees_all_locations_in_org(user):
        return patients
    if user_role_code(user) not in LOCATION_SCOPED_ROLE_CODES:
        return patients.none()
    reach = Q(location_id__in=user_location_ids(user))
    staff = getattr(user, "staff", None)
    if staff is not None:
        team = Pregnancy.objects.filter(status=Pregnancy.STATUS_ACTIVE).filter(
            Q(provider=staff) | Q(nurse=staff) | Q(care_manager=staff)
        )
        owned = ClinicalTask.objects.filter(
            organization_id=org_id,
            source=ClinicalTask.SOURCE_MESSAGE,
            status=ClinicalTask.STATUS_OPEN,
            assigned_to=staff,
        )
        reach |= Q(pk__in=team.values("patient_id")) | Q(pk__in=owned.values("patient_id"))
    return patients.filter(reach)


def her_messages(organization_id, patient_ids):
    """Rows of these patients' conversations at this hospital."""
    return CareMessage.objects.filter(organization_id=organization_id, patient_id__in=patient_ids)


# ── Ownership ────────────────────────────────────────────────────────────────


def owner_for(pregnancy):
    """Her care manager, else her doctor, else her nurse (active, at her
    hospital), else None (the hospital's administrators then hear)."""
    if pregnancy is None:
        return None
    org_id = pregnancy.patient.organization_id
    for role in ("care_manager", "provider", "nurse"):
        staff = getattr(pregnancy, role, None)
        if staff is not None and staff.is_active and staff.user.is_active and staff.user.organization_id == org_id:
            return staff
    return None


def _open_task(patient):
    return (
        ClinicalTask.objects.select_for_update(of=("self",))
        .filter(
            patient=patient,
            organization_id=patient.organization_id,
            source=ClinicalTask.SOURCE_MESSAGE,
            status=ClinicalTask.STATUS_OPEN,
        )
        .select_related("assigned_to__user")
        .first()
    )


def _task_for(patient, pregnancy, *, by, due_at, urgent: bool) -> ClinicalTask:
    """The open task of her conversation, opened now if there is none (the
    patient row is locked by the caller, so two messages cannot open two)."""
    task = _open_task(patient)
    priority = ClinicalTask.PRIORITY_URGENT if urgent else ClinicalTask.PRIORITY_SOON
    if task is None:
        return ClinicalTask.objects.create(
            organization_id=patient.organization_id,
            location=patient.location,
            patient=patient,
            pregnancy=pregnancy,
            patient_name=patient.full_name,
            # Fixed words: her message's text never goes onto the task.
            title=f"Reply to {patient.full_name}'s message",
            detail="Open her conversation in Messages and reply, or mark it handled.",
            priority=priority,
            due_at=due_at,
            assigned_to=owner_for(pregnancy),
            created_by=by,
            source=ClinicalTask.SOURCE_MESSAGE,
            source_code=TASK_CODE,
        )
    if urgent and task.priority != ClinicalTask.PRIORITY_URGENT:
        task.priority = ClinicalTask.PRIORITY_URGENT
        task.save(update_fields=["priority", "updated_at"])
    return task


# ── Her side ─────────────────────────────────────────────────────────────────


def screen(text: str) -> tuple[str, list[str]]:
    """``(urgent_reason, danger codes)``: self-harm words first, then the
    danger-sign catalogue -- the assistant's own screen."""
    codes = screening.danger_signs(text)
    if screening.self_harm(text):
        return CareMessage.URGENT_SELF_HARM, codes
    if codes:
        return CareMessage.URGENT_DANGER_SIGN, codes
    return "", []


def post_from_patient(pregnancy, *, by, text: str, client_id=None) -> tuple[CareMessage, bool]:
    """Store her message (or, for a replayed ``client_id``, answer the stored
    one with nothing sent again). Returns ``(message, created)``."""
    if client_id is None:
        return _create_from_patient(pregnancy, by=by, text=text), True
    return sync.find_or_create(
        CareMessage,
        lookup={"patient": pregnancy.patient, "client_id": client_id},
        create=lambda: _create_from_patient(pregnancy, by=by, text=text, client_id=client_id),
    )


def find_replay(patient, client_id) -> CareMessage | None:
    if client_id is None:
        return None
    return CareMessage.objects.filter(patient=patient, client_id=client_id).first()


@transaction.atomic
def _create_from_patient(pregnancy, *, by, text: str, client_id=None) -> CareMessage:
    patient = Patient.objects.select_for_update(of=("self",)).select_related("location").get(pk=pregnancy.patient_id)
    reason, codes = screen(text)
    urgent = bool(reason)
    now = timezone.now()
    due_at = now + timedelta(hours=REPLY_TARGET_HOURS)
    task = _task_for(patient, pregnancy, by=by, due_at=due_at, urgent=urgent)
    message = CareMessage.objects.create(
        organization_id=patient.organization_id,
        patient=patient,
        pregnancy=pregnancy,
        direction=CareMessage.FROM_PATIENT,
        author=by,
        text=text,
        urgent=urgent,
        urgent_reason=reason,
        danger_codes=codes,
        due_at=due_at,
        task=task,
        client_id=client_id,
    )
    _tell_team(message, pregnancy, task)
    return message


def _tell_team(message: CareMessage, pregnancy, task: ClinicalTask) -> None:
    """In-app only, and never the text: who wrote, and how soon."""
    patient = message.patient
    name = patient.full_name
    owner = task.assigned_to
    owner_users = [owner.user] if owner is not None and owner.is_active and owner.user.is_active else []
    if message.urgent:
        if message.urgent_reason == CareMessage.URGENT_DANGER_SIGN:
            what = ", ".join(catalogue.labels(message.danger_codes))
            text = f"Urgent message from {name}: it may describe a danger sign ({what}). Contact her now."
        else:
            text = f"Urgent message from {name}. Contact her now."
        notify(
            [*recipients.care_team(pregnancy), *owner_users],
            notification_type=Notification.TYPE_CARE_MESSAGE_URGENT,
            text=text[:255],
            target_kind=Notification.TARGET_PATIENT,
            target_id=patient.pk,
        )
        return
    notify(
        owner_users or recipients.care_team(pregnancy),
        notification_type=Notification.TYPE_CARE_MESSAGE_RECEIVED,
        text=f"New message from {name}. Please reply within {REPLY_TARGET_HOURS} hours."[:255],
        target_kind=Notification.TARGET_PATIENT,
        target_id=patient.pk,
    )


def mark_read(patient) -> int:
    """She opened her conversation: every team message she has not read."""
    return CareMessage.objects.filter(
        patient=patient,
        organization_id=patient.organization_id,
        direction=CareMessage.FROM_TEAM,
        read_by_patient_at__isnull=True,
    ).update(read_by_patient_at=timezone.now(), updated_at=timezone.now())


# ── Staff side ───────────────────────────────────────────────────────────────


def _close_open(patient, *, by, how: str, note: str = "", task_note: str) -> int:
    now = timezone.now()
    closed = CareMessage.objects.filter(
        patient=patient,
        organization_id=patient.organization_id,
        direction=CareMessage.FROM_PATIENT,
        handled_at__isnull=True,
    ).update(handled_at=now, handled_by=by, handled_how=how, handled_note=note[:500], updated_at=now)
    ClinicalTask.objects.filter(
        patient=patient,
        organization_id=patient.organization_id,
        source=ClinicalTask.SOURCE_MESSAGE,
        status=ClinicalTask.STATUS_OPEN,
    ).update(
        status=ClinicalTask.STATUS_DONE,
        completed_at=now,
        completed_by=by,
        completion_note=task_note,
        updated_at=now,
    )
    return closed


def _active_pregnancy(patient):
    return Pregnancy.objects.filter(patient=patient, status=Pregnancy.STATUS_ACTIVE).order_by("-created_at").first()


@transaction.atomic
def reply(patient, *, by, text: str) -> tuple[CareMessage, int]:
    """A team message to her. Answers (handles) every open message of hers
    and completes their task. She is told in-app, without the text."""
    patient = Patient.objects.select_for_update().get(pk=patient.pk)
    message = CareMessage.objects.create(
        organization_id=patient.organization_id,
        patient=patient,
        pregnancy=_active_pregnancy(patient),
        direction=CareMessage.FROM_TEAM,
        author=by,
        text=text,
    )
    handled = _close_open(patient, by=by, how=CareMessage.HANDLED_REPLY, task_note="Replied in Messages.")
    notify(
        recipients.patient_user(patient),
        notification_type=Notification.TYPE_CARE_MESSAGE_REPLY,
        text="Your care team sent you a message.",
        target_kind=Notification.TARGET_CARE_MESSAGE,
        target_id=message.pk,
        # 22 Dec 2026: and a push to her phone, fixed words only, never the text.
        channels=(IN_APP, PUSH),
    )
    return message, handled


@transaction.atomic
def mark_handled(patient, *, by, note: str = "") -> int:
    """Handled without a reply (she was called, seen at the clinic...)."""
    patient = Patient.objects.select_for_update().get(pk=patient.pk)
    handled = _close_open(
        patient,
        by=by,
        how=CareMessage.HANDLED_MARKED,
        note=note,
        task_note=f"Marked handled in Messages. {note}".strip()[:2000],
    )
    if handled == 0:
        raise MessagingError("She has no message waiting for an answer.", code="nothing_open", status=409)
    return handled


def handled_by_task(task: ClinicalTask, *, by, note: str = "") -> int:
    """Her message task was completed in the task inbox: her open messages of
    that conversation are handled with it (called by ``complete_task``)."""
    if task.patient_id is None:
        return 0
    now = timezone.now()
    return CareMessage.objects.filter(
        patient_id=task.patient_id,
        organization_id=task.organization_id,
        direction=CareMessage.FROM_PATIENT,
        handled_at__isnull=True,
    ).update(
        handled_at=now, handled_by=by, handled_how=CareMessage.HANDLED_TASK, handled_note=note[:500], updated_at=now
    )


def close_for_transfer(patient, *, sender_id) -> int:
    """A transfer's acceptance (inside its transaction, under its bypass): her
    conversation stays with the sender, its open messages are closed. Her
    open task there is cancelled by ``cancel_open_tasks_for_transfer``."""
    now = timezone.now()
    return CareMessage.objects.filter(
        patient=patient, organization_id=sender_id, direction=CareMessage.FROM_PATIENT, handled_at__isnull=True
    ).update(handled_at=now, handled_how=CareMessage.HANDLED_TRANSFER, updated_at=now)


def open_counts(user) -> dict[str, int]:
    """Conversations waiting in this account's reach (dashboard KPIs): open
    ones, those with a message past its 24-hour target, and those with an open
    urgent message. Three aggregate queries at most, however many messages there are."""
    org_id = user.organization_id
    rows = (
        her_messages(org_id, reachable_patients(user).values("pk"))
        .filter(direction=CareMessage.FROM_PATIENT, handled_at__isnull=True)
        .values("patient_id")
        .annotate(oldest_due=Min("due_at"), urgent_open=Count("pk", filter=Q(urgent=True)))
    )
    return {
        "open": rows.count(),
        "overdue": rows.filter(oldest_due__lt=timezone.now()).count(),
        "urgent": rows.filter(urgent_open__gt=0).count(),
    }
