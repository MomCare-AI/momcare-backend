"""What each side of a transfer reads.

Nothing here follows a foreign key to the *other* hospital's rows: every
cross-tenant name was copied onto the transfer when it was written (see
``models.py``). Under RLS such a join would either drop the row or raise.

Minimal disclosure (Phase 11): until the transfer completes, the receiving
hospital sees her identity summary (name, date of birth, masked national ID,
city), the reason and the sender's referral note -- never her patient id,
pregnancy, readings, risk or anything else clinical. After completion her
record is simply the receiver's own, read through the ordinary patient
endpoints with the patient id returned here.
"""

from __future__ import annotations

from rest_framework import serializers

from momcare_platform.modules.pregnancy.transfers.models import (
    REASON_CHOICES,
    PatientTransfer,
    PatientTransferEvent,
    TransferredPatientSnapshot,
    TransferSnapshotItem,
)


class TransferRequestSerializer(serializers.Serializer):
    patient = serializers.UUIDField()
    to_organization = serializers.UUIDField()
    to_location = serializers.UUIDField(required=False, allow_null=True)
    reason = serializers.ChoiceField(choices=REASON_CHOICES)
    note = serializers.CharField(required=False, allow_blank=True, max_length=2000, default="")

    def validate_note(self, value: str) -> str:
        return value.strip()


class TransferAcceptSerializer(serializers.Serializer):
    location = serializers.UUIDField(required=False, allow_null=True)
    mrn = serializers.CharField(required=False, allow_blank=True, max_length=100, default="")


class TransferDeclineSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500)

    def validate_reason(self, value: str) -> str:
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Say why the transfer is declined.")
        return value


class TransferCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")


class TransferEventSerializer(serializers.ModelSerializer):
    kind_display = serializers.CharField(source="get_kind_display", read_only=True)

    class Meta:
        model = PatientTransferEvent
        fields = ["id", "kind", "kind_display", "side", "detail", "data", "actor_name", "created_at"]
        read_only_fields = fields


def transfer_payload(transfer: PatientTransfer, *, organization_id, with_events: bool = False) -> dict:
    """One transfer as ``organization_id``'s side sees it."""
    outgoing = str(transfer.from_organization_id) == str(organization_id)
    completed = transfer.status == PatientTransfer.STATUS_COMPLETED
    body = {
        "id": str(transfer.id),
        "direction": "outgoing" if outgoing else "incoming",
        "status": transfer.status,
        "status_display": transfer.get_status_display(),
        "reason": transfer.reason,
        "reason_display": transfer.get_reason_display(),
        "note": transfer.note,
        "patient_summary": transfer.patient_summary,
        # The sender always knows its own patient; the receiver learns her id
        # only once she is its patient.
        "patient_id": str(transfer.patient_id) if (outgoing or completed) else None,
        "from_hospital": {"id": str(transfer.from_organization_id), "name": transfer.from_organization_name},
        "to_hospital": {"id": str(transfer.to_organization_id), "name": transfer.to_organization_name},
        "requested_location": (
            {"id": str(transfer.to_location_id), "name": transfer.to_location_name}
            if transfer.to_location_id
            else None
        ),
        "final_location": (
            {"id": str(transfer.final_location_id), "name": transfer.final_location_name}
            if transfer.final_location_id
            else None
        ),
        "requested_by_name": transfer.requested_by_name,
        "requested_at": transfer.requested_at,
        "decided_by_name": transfer.decided_by_name,
        "decided_at": transfer.decided_at,
        "decline_reason": transfer.decline_reason,
        "cancelled_by_name": transfer.cancelled_by_name,
        "cancelled_at": transfer.cancelled_at,
        "cancel_reason": transfer.cancel_reason,
        "completed_at": transfer.completed_at,
        "summary": transfer.summary if completed else {},
        "can_accept": (not outgoing) and transfer.status == PatientTransfer.STATUS_REQUESTED,
        "can_decline": (not outgoing) and transfer.status == PatientTransfer.STATUS_REQUESTED,
        "can_cancel": outgoing and transfer.status == PatientTransfer.STATUS_REQUESTED,
    }
    if outgoing and completed:
        body["snapshot_id"] = (transfer.summary or {}).get("snapshot_id")
    if with_events:
        body["events"] = TransferEventSerializer(transfer.events.all(), many=True).data
    return body


class TransferredPatientListSerializer(serializers.ModelSerializer):
    """One row of the sender's "transferred out" list: a read-only badge."""

    transfer_id = serializers.UUIDField(read_only=True)
    badge = serializers.SerializerMethodField()
    read_only = serializers.SerializerMethodField()
    date_of_birth = serializers.SerializerMethodField()
    mrn = serializers.SerializerMethodField()
    from_location_name = serializers.SerializerMethodField()

    class Meta:
        model = TransferredPatientSnapshot
        fields = [
            "id",
            "transfer_id",
            "patient_ref",
            "patient_name",
            "date_of_birth",
            "mrn",
            "from_location_name",
            "transferred_to_name",
            "transferred_at",
            "reading_count",
            "badge",
            "read_only",
        ]
        read_only_fields = fields

    def get_badge(self, obj) -> str:
        return "transferred_out"

    def get_read_only(self, obj) -> bool:
        return True

    def get_date_of_birth(self, obj):
        return (obj.data.get("patient") or {}).get("date_of_birth")

    def get_mrn(self, obj) -> str:
        return (obj.data.get("patient") or {}).get("mrn", "")

    def get_from_location_name(self, obj) -> str:
        return ((obj.data.get("patient") or {}).get("location") or {}).get("name", "")


class TransferredPatientDetailSerializer(TransferredPatientListSerializer):
    record = serializers.JSONField(source="data", read_only=True)

    class Meta(TransferredPatientListSerializer.Meta):
        fields = [*TransferredPatientListSerializer.Meta.fields, "record", "created_at"]
        read_only_fields = fields


class SnapshotReadingSerializer(serializers.ModelSerializer):
    class Meta:
        model = TransferSnapshotItem
        fields = ["id", "occurred_at", "data"]
        read_only_fields = fields
