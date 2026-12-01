"""Instructions to the patient and the tips she sees."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common.obstetrics import calculate_gestational_age
from momcare_platform.core.notifications import recipients
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.guidance.models import PatientInstruction, PregnancyTip
from momcare_platform.modules.pregnancy.shared import local_today


@transaction.atomic
def create_instruction(pregnancy, *, category: str, text: str, by) -> PatientInstruction:
    patient = pregnancy.patient
    instruction = PatientInstruction.objects.create(
        organization_id=patient.organization_id,
        patient=patient,
        pregnancy=pregnancy,
        category=category,
        text=text.strip(),
        created_by=by,
    )
    notify(
        recipients.patient_user(patient),
        notification_type=Notification.TYPE_INSTRUCTION_RECEIVED,
        text=f"New {instruction.get_category_display().lower()} from your care team.",
        target_kind=Notification.TARGET_INSTRUCTION,
        target_id=instruction.pk,
    )
    return instruction


def mark_read(instruction: PatientInstruction) -> PatientInstruction:
    if instruction.read_at is None:
        instruction.read_at = timezone.now()
        instruction.save(update_fields=["read_at", "updated_at"])
    return instruction


def current_week(pregnancy) -> int | None:
    age = calculate_gestational_age(pregnancy.edd, local_today(pregnancy)) if pregnancy else None
    return age.weeks if age else None


def tips_for_week(week: int):
    return PregnancyTip.objects.filter(is_active=True, week_from__lte=week, week_to__gte=week).order_by(
        "order", "week_from"
    )
