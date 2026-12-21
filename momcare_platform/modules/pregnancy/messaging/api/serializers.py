"""Request bodies and the two payload shapes (hers, staff).

Her payload never carries the urgency flag, the handling note or who on the
team handled it; the staff payload carries everything. Authors are read
through ``related_or_none`` (prefetched, never joined: Phase 11).
"""

from __future__ import annotations

from django.conf import settings
from django.utils import timezone
from rest_framework import serializers

from momcare_platform.core.common.people import related_or_none
from momcare_platform.modules.pregnancy.assistant import screening
from momcare_platform.modules.pregnancy.messaging.models import MAX_NOTE, MAX_TEXT, CareMessage
from momcare_platform.modules.pregnancy.visits.api.serializers import StrictSerializer

ROLE_LABELS = {
    settings.ROLE_PROVIDER: "Doctor",
    settings.ROLE_NURSE: "Nurse",
    settings.ROLE_CARE_MANAGER: "Care manager",
    settings.ROLE_HOSPITAL_ADMIN: "Hospital",
    settings.ROLE_PATIENT: "Patient",
}


class MessageSerializer(StrictSerializer):
    text = serializers.CharField(min_length=1, max_length=MAX_TEXT, trim_whitespace=True)


class HerMessageSerializer(MessageSerializer):
    client_id = serializers.UUIDField(required=False, allow_null=True)
    # The language of her notice (default: read from her text's script).
    language = serializers.ChoiceField(choices=("en", "ur"), required=False)


class HandledSerializer(StrictSerializer):
    note = serializers.CharField(required=False, allow_blank=True, max_length=MAX_NOTE, trim_whitespace=True)


def _person(user) -> dict | None:
    if user is None:
        return None
    role = getattr(getattr(user, "role", None), "code", None)
    return {
        "id": str(user.pk),
        "name": user.get_full_name() or "",
        "role": role,
        "role_label": ROLE_LABELS.get(role or "", ""),
    }


def her_payload(message: CareMessage) -> dict:
    """``{id, direction, from, author, text, created_at, read_at, answered}``.
    ``from`` is ``you`` or ``care_team``; ``author`` names a team writer only
    ({name, role_label}); ``read_at`` is when she opened a team message;
    ``answered``: her message has been answered or handled."""
    from_team = message.direction == CareMessage.FROM_TEAM
    author = _person(related_or_none(message, "author")) if from_team else None
    return {
        "id": str(message.pk),
        "direction": message.direction,
        "from": "care_team" if from_team else "you",
        "author": {"name": author["name"], "role_label": author["role_label"]} if author is not None else None,
        "text": message.text,
        "created_at": message.created_at,
        "read_at": message.read_by_patient_at if from_team else None,
        "answered": None if from_team else message.handled_at is not None,
    }


def staff_payload(message: CareMessage, *, now=None) -> dict:
    now = now or timezone.now()
    is_open = message.is_open
    return {
        "id": str(message.pk),
        "direction": message.direction,
        "author": _person(related_or_none(message, "author")),
        "text": message.text,
        "created_at": message.created_at,
        "pregnancy_id": str(message.pregnancy_id) if message.pregnancy_id else None,
        "urgent": message.urgent,
        "urgent_reason": message.urgent_reason or None,
        "danger_signs": screening.sign_rows(list(message.danger_codes or []), "en"),
        "due_at": message.due_at,
        "is_open": is_open,
        "overdue": bool(is_open and message.due_at is not None and message.due_at < now),
        "handled_at": message.handled_at,
        "handled_how": message.handled_how or None,
        "handled_by": _person(related_or_none(message, "handled_by")),
        "handled_note": message.handled_note,
        "read_by_patient_at": message.read_by_patient_at,
        "task_id": str(message.task_id) if message.task_id else None,
    }
