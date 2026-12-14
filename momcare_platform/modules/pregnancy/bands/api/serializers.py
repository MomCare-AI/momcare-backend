"""Band programme payloads (Phase 10A).

The NGO's view is built here as plain dictionaries, field by field, so it is
obvious what leaves: band serial / status / battery / last sync; a mother's
name and area only while she consents (D22); a hospital's name. There is no
pregnancy, patient id, reading, risk or note anywhere in these shapes -- the
hard data rule -- and a test walks every NGO endpoint for clinical keys.
"""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from momcare_platform.core.common.validators import check_not_past
from momcare_platform.modules.pregnancy.bands import services
from momcare_platform.modules.pregnancy.bands.models import (
    SUBSIDY_CHOICES,
    BandApplication,
    BandEvent,
    BandLoan,
    NgoTask,
)
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceModel


def _area(application: BandApplication) -> dict:
    return {
        "country_code": application.country_code,
        "admin1": application.admin1_id,
        "province": application.admin1.name if application.admin1_id else None,
        "admin2": application.admin2_id,
        "district": application.admin2.name if application.admin2 is not None else None,
        "label": ", ".join(a.name for a in (application.admin2, application.admin1) if a is not None),
    }


def event_payload(event: BandEvent) -> dict:
    return {
        "id": str(event.pk),
        "at": event.created_at,
        "type": event.event_type,
        "type_label": event.get_event_type_display(),
        "note": event.note,
    }


def band_payload(device: Device, *, loan: BandLoan | None = None, events=None, now=None, snapshot=None) -> dict:
    loan = loan if loan is not None else services.open_loan(device)
    visible = services.holder_visible(loan, snapshot)
    model = device.model
    body: dict[str, Any] = {
        "id": str(device.pk),
        "serial": device.serial_number,
        "batch": device.ngo_batch,
        "status": services.live_status(device, loan, now=now),
        "lifecycle_status": device.ngo_status,
        "lifecycle_status_label": device.get_ngo_status_display(),
        "battery_percent": device.battery_pct,
        "last_sync_at": device.last_seen_at,
        "model": {"id": str(model.pk), "manufacturer": model.manufacturer, "model_name": model.model_name}
        if model is not None
        else None,
        "loan": None,
        "holder_name": None,
        "hospital_name": None,
    }
    if loan is not None:
        body["loan"] = {
            "id": str(loan.pk),
            "borrower": loan.borrower_kind,
            "subsidy_level": loan.subsidy_level,
            "loaned_at": loan.loaned_at,
            "due_back_on": loan.due_back_on,
            "recall_requested_at": loan.recall_requested_at,
            "recall_reason": loan.recall_reason,
            "application_id": str(loan.application_id) if loan.application_id else None,
            "consent_withdrawn": loan.borrower_kind == BandLoan.BORROWER_MOTHER and not visible,
        }
        body["holder_name"] = loan.holder_name if visible and loan.holder_name else None
        body["hospital_name"] = loan.hospital_name or None
    if events is not None:
        body["events"] = [event_payload(e) for e in events]
    return body


def application_payload(application: BandApplication, snapshot=None) -> dict:
    visible = services.applicant_visible(application, snapshot)
    device = application.allocated_device
    return {
        "id": str(application.pk),
        "source": application.source,
        "status": application.status,
        "requested_at": application.created_at,
        # Her identity and area only while she consents (D22).
        "consent_active": visible,
        "applicant_name": application.applicant_name if visible else None,
        "area": _area(application) if visible else None,
        "applicant_note": application.applicant_note if visible else None,
        "hospital_name": application.hospital_name or None,
        "eligibility_notes": application.eligibility_notes,
        "decision_note": application.decision_note,
        "decided_at": application.decided_at,
        "allocated_band_id": str(device.pk) if device is not None else None,
        "allocated_band_serial": device.serial_number if device is not None else None,
        "allocated_at": application.allocated_at,
    }


def my_application_payload(application: BandApplication, ngo_name: str) -> dict:
    """Her own view of her application (her app)."""
    device = application.allocated_device
    return {
        "id": str(application.pk),
        "ngo": {"id": str(application.ngo_id), "name": ngo_name},
        "source": application.source,
        "status": application.status,
        "requested_at": application.created_at,
        "area": _area(application),
        "note": application.applicant_note,
        "decision_note": application.decision_note,
        "decided_at": application.decided_at,
        "allocated_band_serial": device.serial_number if device is not None else None,
        "allocated_at": application.allocated_at,
        # She pairs it in My Device once enrolled at a hospital (D18).
        "next_step": (
            "Pair this band in My Device once you are enrolled at a hospital." if device is not None else None
        ),
    }


# What every task list selects with its tasks (one query for the page).
TASK_RELATED = (
    "device",
    "assigned_to",
    "community_member",
    "supply_item",
    "training_record__crew_member",
    "training_record__user",
)


def _subject(task: NgoTask) -> str:
    if task.device_id:
        return "band"
    if task.community_member_id:
        return "community_member"
    if task.supply_item_id:
        return "supply_item"
    return "training_record"


def task_payload(task: NgoTask) -> dict:
    assignee = task.assigned_to
    record = task.training_record
    return {
        "id": str(task.pk),
        "type": task.task_type,
        "type_label": task.get_task_type_display(),
        "title": task.title,
        "detail": task.detail,
        "status": task.status,
        "due_at": task.due_at,
        "is_overdue": task.is_overdue,
        # Phase 21: a task is about a band or a woman in the NGO's register;
        # Phase 22: or a supply item, or a training record.
        "subject": _subject(task),
        "band_id": str(task.device_id) if task.device_id else None,
        "band_serial": task.device.serial_number if task.device else None,
        "community_member": (
            {"id": str(task.community_member.pk), "name": task.community_member.name or "(de-identified)"}
            if task.community_member
            else None
        ),
        "referral_id": str(task.referral_id) if task.referral_id else None,
        "supply_item": (
            {"id": str(task.supply_item.pk), "name": task.supply_item.name, "unit": task.supply_item.unit}
            if task.supply_item
            else None
        ),
        "training_record": (
            {
                "id": str(record.pk),
                "course": record.course,
                "holder": (
                    record.crew_member.name
                    if record.crew_member
                    else (record.user.full_name or record.user.email if record.user else "")
                ),
                "expires_on": record.expires_on,
            }
            if record is not None
            else None
        ),
        "assigned_to": (
            {"id": str(assignee.pk), "name": assignee.full_name or assignee.email} if assignee is not None else None
        ),
        "completed_at": task.completed_at,
        "resolution_note": task.resolution_note,
        "created_at": task.created_at,
    }


# ── Inputs ──────────────────────────────────────────────────────────────────


class AddBandsSerializer(serializers.Serializer):
    batch = serializers.CharField(max_length=40)
    quantity = serializers.IntegerField(required=False, min_value=1, max_value=services.MAX_BATCH)
    serials = serializers.ListField(
        child=serializers.CharField(max_length=64), required=False, allow_empty=False, max_length=services.MAX_BATCH
    )
    model = serializers.PrimaryKeyRelatedField(
        queryset=DeviceModel.objects.filter(is_active=True), required=False, allow_null=True
    )

    def validate_serials(self, value):
        from momcare_platform.core.common.validators import validate_registration_number  # noqa: PLC0415

        for serial in value:
            try:
                validate_registration_number(serial.strip())
            except Exception as exc:  # Django ValidationError -> a field error
                raise serializers.ValidationError(f"{serial}: {getattr(exc, 'messages', [str(exc)])[0]}") from exc
        return value

    def validate(self, attrs):
        if bool(attrs.get("quantity")) == bool(attrs.get("serials")):
            raise serializers.ValidationError({"quantity": "Send either quantity or serials (not both)."})
        return attrs


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class NoteSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")


class LendSerializer(serializers.Serializer):
    organization = serializers.UUIDField()
    subsidy_level = serializers.ChoiceField(choices=SUBSIDY_CHOICES, default="standard")
    due_back_on = serializers.DateField(required=False, allow_null=True)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")

    def validate_due_back_on(self, value):
        return check_not_past(value, "The due-back date")


class AllocateSerializer(serializers.Serializer):
    band = serializers.UUIDField(required=False, allow_null=True)
    subsidy_level = serializers.ChoiceField(choices=SUBSIDY_CHOICES, default="standard")
    due_back_on = serializers.DateField(required=False, allow_null=True)

    def validate_due_back_on(self, value):
        return check_not_past(value, "The due-back date")


class EligibilitySerializer(serializers.Serializer):
    eligibility_notes = serializers.CharField(max_length=2000, allow_blank=True)


class TaskUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=[NgoTask.STATUS_OPEN, NgoTask.STATUS_IN_PROGRESS, NgoTask.STATUS_CANCELLED], required=False
    )
    assigned_to = serializers.UUIDField(required=False, allow_null=True)
    resolution_note = serializers.CharField(max_length=2000, required=False, allow_blank=True)


class MyApplicationSerializer(serializers.Serializer):
    ngo = serializers.UUIDField()
    country_code = serializers.CharField(max_length=2, required=False, allow_blank=True, default="")
    admin1 = serializers.IntegerField()
    admin2 = serializers.IntegerField(required=False, allow_null=True)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    # Her agreement to share her name and area with this NGO (D22).
    consent = serializers.BooleanField()


class HospitalApplicationSerializer(serializers.Serializer):
    patient = serializers.UUIDField()
    ngo = serializers.UUIDField()
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    consent_confirmed = serializers.BooleanField(required=False, default=False)
