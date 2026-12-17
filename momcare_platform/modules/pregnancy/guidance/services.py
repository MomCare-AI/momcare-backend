"""Instructions to the patient and the tips she sees."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common.obstetrics import calculate_gestational_age, postnatal_day
from momcare_platform.core.content.models import KIND_TIP, KIND_WEEKLY
from momcare_platform.core.content.services import resolve_all
from momcare_platform.core.notifications import recipients
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.guidance.content import served_tip, served_week
from momcare_platform.modules.pregnancy.guidance.models import PatientInstruction, WeeklyContent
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
    """Her pregnancy week today; None without dating, and None after the birth
    (the EDD keeps counting then, and antenatal tips would follow her home)."""
    if pregnancy is None or pregnancy.delivered_on is not None:
        return None
    age = calculate_gestational_age(pregnancy.edd, local_today(pregnancy))
    return age.weeks if age else None


def tips_for_week(week: int) -> list[dict]:
    """This week's tips as her app receives them. Phase 20: each seeded tip
    with its published override laid over it (and tips that exist only as
    published content), from ``core/content``; a broken override falls back to
    the seeded tip. Two queries."""
    tips = []
    for key, payload in resolve_all(KIND_TIP).items():
        if payload.get("active", True) and payload["week_from"] <= week <= payload["week_to"]:
            tips.append(served_tip(key, payload) | {"_order": (payload.get("order", 0), payload["week_from"])})
    tips.sort(key=lambda tip: (tip["_order"], tip["title_en"]))
    return [{k: v for k, v in tip.items() if k != "_order"} for tip in tips]


# ── Weekly content (Phase 20, design P5) ──────────────────────────────────────


def her_week(pregnancy) -> tuple[str | None, int | None]:
    """Which week of which stage she is in: ``("pregnancy", gestational
    week)`` before the birth, ``("postnatal", week since the birth, 1-based)``
    after it; ``(None, None)`` without dating."""
    if pregnancy is None:
        return None, None
    delivered_on = pregnancy.delivered_on
    if delivered_on is not None:
        day = postnatal_day(delivered_on, local_today(pregnancy))
        return (WeeklyContent.STAGE_POSTNATAL, day // 7 + 1) if day is not None else (None, None)
    week = current_week(pregnancy)
    return (WeeklyContent.STAGE_PREGNANCY, week) if week is not None else (None, None)


def baby_born_alive(pregnancy) -> bool:
    """Whether the birth record names a baby born alive. The postnatal weeks
    are written about feeding and caring for the baby, so they are served
    only then (17 Dec 2026 review: after a stillbirth her app read "Feeding
    your baby" the next week). Like the water log's breastfeeding line, a
    death after the record locks is never written back to it."""
    from momcare_platform.modules.pregnancy.delivery import catalogue  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.delivery.models import Newborn  # noqa: PLC0415

    birth = pregnancy.birth
    if birth is None:
        return False
    return Newborn.objects.filter(birth_record=birth, outcome=catalogue.OUTCOME_LIVE_BIRTH).exists()


def weekly_entries(stage: str, week: int, *, request=None) -> tuple[dict | None, dict | None]:
    """This week's and next week's entries (None where there is none)."""
    entries = resolve_all(KIND_WEEKLY)

    def entry(n: int) -> dict | None:
        key = f"{stage}-{n}"
        payload = entries.get(key)
        return served_week(key, payload, request=request) if payload else None

    return entry(week), entry(week + 1)
