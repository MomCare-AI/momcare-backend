"""Read shapes for the platform-admin console (Phase 9).

**No clinical data, ever.** Every shape here is built from an explicit field
list of organisation, account and decision data: names, contact details of the
hospital and its owner, statuses, review notes, counts. No serializer here
touches a patient, pregnancy, reading, risk assessment, alert, document or
note; the overview's patient/reading/alert figures are bare integers computed
in ``views``. The tests assert that clinical keys never appear in any console
response.
"""

from __future__ import annotations

from rest_framework import serializers

from momcare_platform.core.organization import review
from momcare_platform.core.organization.models import (
    Organization,
    OrganizationDeactivationRequest,
    OrganizationDecision,
)
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users.models import User


def _person(user) -> dict | None:
    if user is None:
        return None
    return {"id": str(user.pk), "name": user.get_full_name(), "email": user.email}


class DecisionSerializer(serializers.ModelSerializer):
    action_display = serializers.CharField(source="get_action_display", read_only=True)
    decided_by_name = serializers.SerializerMethodField()

    class Meta:
        model = OrganizationDecision
        fields = [
            "id",
            "action",
            "action_display",
            "from_status",
            "to_status",
            "decided_by_id",
            "decided_by_email",
            "decided_by_name",
            "note",
            "email_status",
            "created_at",
        ]
        read_only_fields = fields

    def get_decided_by_name(self, obj) -> str:
        return obj.decided_by.get_full_name() if obj.decided_by_id and obj.decided_by else ""


class HospitalListSerializer(serializers.ModelSerializer):
    """One row of the applications / hospitals list."""

    status_display = serializers.CharField(source="get_status_display", read_only=True)
    submitted_at = serializers.DateTimeField(source="created_at", read_only=True)
    owner_name = serializers.SerializerMethodField()
    owner_email = serializers.SerializerMethodField()
    reviewed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = Organization
        fields = [
            "id",
            "name",
            "status",
            "status_display",
            "is_active",
            "license_number",
            "email",
            "phone",
            "city",
            "state",
            "country",
            "country_code",
            "owner_name",
            "owner_email",
            "submitted_at",
            "reviewed_at",
            "reviewed_by_name",
        ]
        read_only_fields = fields

    def get_owner_name(self, obj) -> str:
        return obj.owner.get_full_name() if obj.owner_id and obj.owner else ""

    def get_owner_email(self, obj) -> str:
        return obj.owner.email if obj.owner_id and obj.owner else ""

    def get_reviewed_by_name(self, obj) -> str:
        return obj.reviewed_by.get_full_name() if obj.reviewed_by_id and obj.reviewed_by else ""


class DirectoryRowSerializer(HospitalListSerializer):
    """The organisations directory: the list row plus live counts (integers only)."""

    location_total = serializers.IntegerField(read_only=True)
    staff_total = serializers.IntegerField(read_only=True)
    patient_total = serializers.IntegerField(read_only=True)
    organization_type = serializers.SerializerMethodField()

    class Meta(HospitalListSerializer.Meta):
        fields = [
            *HospitalListSerializer.Meta.fields,
            "organization_type",
            "deactivated_at",
            "location_total",
            "staff_total",
            "patient_total",
        ]
        read_only_fields = fields

    def get_organization_type(self, obj) -> str:
        # NGOs join this directory in Phase 10A, as their own type.
        return "hospital"


class HospitalDetailSerializer(serializers.ModelSerializer):
    """The review page: everything a reviewer checks, the decision history,
    and which buttons are allowed now (from the same table the API enforces)."""

    status_display = serializers.CharField(source="get_status_display", read_only=True)
    submitted_at = serializers.DateTimeField(source="created_at", read_only=True)
    owner = serializers.SerializerMethodField()
    contact = serializers.SerializerMethodField()
    address = serializers.SerializerMethodField()
    review = serializers.SerializerMethodField()
    license = serializers.SerializerMethodField()
    counts = serializers.SerializerMethodField()
    deactivation = serializers.SerializerMethodField()
    available_actions = serializers.SerializerMethodField()
    reason_required_actions = serializers.SerializerMethodField()
    decisions = serializers.SerializerMethodField()
    timezone = serializers.CharField(read_only=True)

    class Meta:
        model = Organization
        fields = [
            "id",
            "name",
            "status",
            "status_display",
            "is_active",
            "submitted_at",
            "updated_at",
            "license_number",
            "license",
            "owner",
            "contact",
            "address",
            "timezone",
            "established_date",
            "review",
            "counts",
            "deactivation",
            "available_actions",
            "reason_required_actions",
            "decisions",
        ]
        read_only_fields = fields

    def get_owner(self, obj) -> dict | None:
        if obj.owner is None:
            return None
        return {**_person(obj.owner), "phone": obj.owner.phone or ""}  # type: ignore[dict-item]

    def get_contact(self, obj) -> dict:
        return {"email": obj.email, "phone": obj.phone}

    def get_address(self, obj) -> dict:
        return {
            "line1": obj.address_line1,
            "line2": obj.address_line2,
            "city": obj.city,
            "state": obj.state,
            "postal_code": obj.postal_code,
            "country": obj.country,
            "country_code": obj.country_code,
        }

    def get_review(self, obj) -> dict:
        return {
            "reviewed_at": obj.reviewed_at,
            "reviewed_by": _person(obj.reviewed_by),
            "review_note": obj.review_note,
        }

    def get_license(self, obj) -> dict:
        document = obj.license_document
        uploaded = document is not None and document.has_file
        return {
            "uploaded": uploaded,
            "uploaded_at": document.created_at if uploaded else None,
            "mime_type": document.mime_type if uploaded else None,
        }

    def get_counts(self, obj) -> dict:
        return {
            "locations": obj.location_count,
            "staff": obj.staff_count,
            "patients": obj.patient_count,
        }

    def get_deactivation(self, obj) -> dict:
        pending = obj.deactivation_requests.filter(status=OrganizationDeactivationRequest.STATUS_PENDING).first()
        return {
            "is_active": obj.is_active,
            "deactivated_at": obj.deactivated_at,
            "deactivation_reason": obj.deactivation_reason,
            "pending_request_id": str(pending.pk) if pending else None,
        }

    def get_available_actions(self, obj) -> list[str]:
        return review.available_actions(obj.status)

    def get_reason_required_actions(self, obj) -> list[str]:
        return sorted(review.REASON_REQUIRED)

    def get_decisions(self, obj) -> list:
        rows = obj.decisions.select_related("decided_by").order_by("-created_at", "-id")
        return DecisionSerializer(rows, many=True).data


class DeactivationRequestSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    organization = serializers.SerializerMethodField()
    requested_by = serializers.SerializerMethodField()
    reviewed_by = serializers.SerializerMethodField()

    class Meta:
        model = OrganizationDeactivationRequest
        fields = [
            "id",
            "organization",
            "reason",
            "status",
            "status_display",
            "requested_by",
            "reviewed_by",
            "reviewed_at",
            "review_note",
            "created_at",
        ]
        read_only_fields = fields

    def get_organization(self, obj) -> dict:
        org = obj.organization
        return {"id": str(org.pk), "name": org.name, "status": org.status, "is_active": org.is_active}

    def get_requested_by(self, obj) -> dict | None:
        return _person(obj.requested_by)

    def get_reviewed_by(self, obj) -> dict | None:
        return _person(obj.reviewed_by)


class ActivitySerializer(serializers.ModelSerializer):
    actor_name = serializers.SerializerMethodField()
    organization_name = serializers.SerializerMethodField()
    organization_type = serializers.SerializerMethodField()
    target_type_display = serializers.CharField(source="get_target_type_display", read_only=True)

    class Meta:
        model = PlatformAuditLog
        fields = [
            "id",
            "created_at",
            "actor_id",
            "actor_email",
            "actor_name",
            "action",
            "target_type",
            "target_type_display",
            "target_id",
            "target_label",
            "organization_id",
            "organization_name",
            "organization_type",
            "note",
            "metadata",
        ]
        read_only_fields = fields

    def get_actor_name(self, obj) -> str:
        return obj.actor.get_full_name() if obj.actor_id and obj.actor else ""

    def get_organization_name(self, obj) -> str:
        return obj.organization.name if obj.organization_id and obj.organization else ""

    def get_organization_type(self, obj) -> str | None:
        return "hospital" if obj.organization_id else None


class AccountSerializer(serializers.ModelSerializer):
    """Identity fields only (Phase 9 user governance): who, which role, which
    hospital, whether the account is on, when it last signed in. Nothing from
    a patient record -- a patient account shows the same fields as anyone."""

    full_name = serializers.CharField(read_only=True)
    role_code = serializers.CharField(read_only=True)
    role_name = serializers.SerializerMethodField()
    organization_name = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "first_name",
            "last_name",
            "full_name",
            "role_code",
            "role_name",
            "organization_id",
            "organization_name",
            "is_active",
            "last_login",
            "created_at",
        ]
        read_only_fields = fields

    def get_role_name(self, obj) -> str:
        return obj.role.name if obj.role_id and obj.role else ""

    def get_organization_name(self, obj) -> str:
        return obj.organization.name if obj.organization_id and obj.organization else ""


class AccountDetailSerializer(AccountSerializer):
    active_sessions = serializers.IntegerField(read_only=True)
    mfa_enabled = serializers.BooleanField(read_only=True)
    is_platform_admin = serializers.SerializerMethodField()

    class Meta(AccountSerializer.Meta):
        fields = [*AccountSerializer.Meta.fields, "active_sessions", "mfa_enabled", "is_platform_admin"]
        read_only_fields = fields

    def get_is_platform_admin(self, obj) -> bool:
        from django.conf import settings  # noqa: PLC0415

        return bool(obj.is_superuser or obj.role_code == settings.ROLE_PLATFORM_ADMIN)


class DecisionInputSerializer(serializers.Serializer):
    """``{note}`` for every decision. Required-ness is the service's rule
    (``organization/review.py``), so Django admin cannot skip it either."""

    note = serializers.CharField(required=False, allow_blank=True, default="", max_length=review.NOTE_MAX_LENGTH)


class ReasonInputSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default="", max_length=review.NOTE_MAX_LENGTH)
