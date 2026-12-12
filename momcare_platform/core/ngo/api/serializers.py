"""Serializers for the NGO application, the console's NGO screens and the NGO
portal's own profile, members and service areas (Phase 10A).

Nothing here carries clinical data: an NGO is organisation, document and
account data only (the hard data rule).
"""

from __future__ import annotations

import json
import re

from django.utils import timezone
from rest_framework import serializers

from momcare_platform.core.common.countries import country_name, is_country_code
from momcare_platform.core.common.parsers import SafeJSONField
from momcare_platform.core.common.validators import (
    ValidatedFieldsMixin,
    validate_national_id,
)
from momcare_platform.core.geo.models import AdminArea
from momcare_platform.core.ngo import review
from momcare_platform.core.ngo.models import (
    BADGE_TEXT,
    DESIGNATIONS,
    REGISTRATION_AUTHORITIES,
    REGISTRATION_TYPES,
    Ngo,
    NgoDocument,
    NgoInfoRequest,
    NgoServiceArea,
)
from momcare_platform.core.users.models import User

# Pakistan's CNIC, the frontend's own pattern (ngo-onboarding/schemas.ts). Other
# countries' national IDs follow the general Phase 1 rule only.
CNIC_RE = re.compile(r"^\d{5}-\d{7}-\d$")
MAX_SERVICE_AREAS = 50


def area_label(area: AdminArea | None) -> str | None:
    return area.name if area is not None else None


def resolve_area(country_code: str, admin1, admin2) -> tuple[AdminArea, AdminArea | None]:
    """``admin1`` (required) and ``admin2`` ids -> rows, checked to belong to
    the country and to each other. Raises a field-keyed ValidationError."""
    errors: dict[str, str] = {}
    a1 = AdminArea.objects.filter(pk=admin1, level=AdminArea.LEVEL_1).first() if admin1 else None
    if a1 is None:
        errors["admin1"] = "Choose a province / state from the list."
    elif a1.country_id != country_code:
        errors["admin1"] = "This province / state is not in the chosen country."
    a2 = None
    if admin2:
        a2 = AdminArea.objects.filter(pk=admin2, level=AdminArea.LEVEL_2).first()
        if a2 is None:
            errors["admin2"] = "Choose a district from the list."
        elif a1 is not None and a2.parent_id != a1.pk:
            errors["admin2"] = "This district is not in the chosen province / state."
    if errors:
        raise serializers.ValidationError(errors)
    assert a1 is not None  # noqa: S101 - errors raised above otherwise
    return a1, a2


class ServiceAreaInputSerializer(serializers.Serializer):
    country_code = serializers.CharField(max_length=2, required=False, allow_blank=True)
    admin1 = serializers.IntegerField()
    admin2 = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, attrs):
        code = (attrs.get("country_code") or self.context.get("default_country") or "").upper()
        if not is_country_code(code):
            raise serializers.ValidationError({"country_code": "Unknown country code. Use an ISO code such as PK."})
        admin1, admin2 = resolve_area(code, attrs["admin1"], attrs.get("admin2"))
        return {"country_code": code, "admin1": admin1, "admin2": admin2}


class NgoApplicationSerializer(ValidatedFieldsMixin, serializers.Serializer):
    """``POST /api/ngo-applications/`` (multipart). Files are named by document
    type: ``registration_certificate`` and ``authorization_letter`` (required),
    ``incorporation_certificate``, ``renewal_certificate``, ``ntn_document``,
    ``other`` (optional). ``service_areas`` is a JSON array (a string in a
    multipart form) of ``{admin1, admin2?, country_code?}``."""

    field_rules = {
        "name": "org_name",
        "email": "email",
        "phone": "phone",
        "address": "address_line",
        "registration_number": "registration_number",
        "rep_name": "person_name",
        "rep_email": "email",
        "rep_phone": "phone",
    }

    name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    phone = serializers.CharField(max_length=20)
    website = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    country_code = serializers.CharField(max_length=2, required=False, default="PK")
    admin1 = serializers.IntegerField()
    admin2 = serializers.IntegerField(required=False, allow_null=True)
    address = serializers.CharField(max_length=255)

    registration_authority = serializers.ChoiceField(choices=REGISTRATION_AUTHORITIES)
    registration_type = serializers.ChoiceField(choices=REGISTRATION_TYPES)
    registration_number = serializers.CharField(max_length=40)
    registration_date = serializers.DateField()
    registration_expiry_date = serializers.DateField(required=False, allow_null=True)
    ntn = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")

    rep_name = serializers.CharField(max_length=120)
    rep_national_id = serializers.CharField(max_length=20)
    rep_designation = serializers.ChoiceField(choices=DESIGNATIONS)
    rep_email = serializers.EmailField(max_length=254)
    rep_phone = serializers.CharField(max_length=20)

    service_areas = SafeJSONField()
    declaration_accepted = serializers.BooleanField()

    def validate_website(self, value: str) -> str:
        value = value.strip()
        if value and not re.match(r"^https?://\S+\.\S+$", value):
            raise serializers.ValidationError("Enter a full URL, e.g. https://example.org")
        return value

    def validate_country_code(self, value: str) -> str:
        code = (value or "").strip().upper()
        if not is_country_code(code):
            raise serializers.ValidationError("Unknown country code. Use an ISO code such as PK.")
        return code

    def validate_registration_date(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError("Registration date cannot be in the future.")
        return value

    def validate_rep_national_id(self, value: str) -> str:
        value = value.strip()
        validate_national_id(value)
        return value

    def validate_declaration_accepted(self, value: bool) -> bool:
        if value is not True:
            raise serializers.ValidationError("Confirm the declaration before submitting.")
        return value

    def validate_service_areas(self, value):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise serializers.ValidationError("Send a JSON array of {admin1, admin2}.") from exc
        if not isinstance(value, list) or not value:
            raise serializers.ValidationError("Choose at least one area of operation.")
        if len(value) > MAX_SERVICE_AREAS:
            raise serializers.ValidationError(f"At most {MAX_SERVICE_AREAS} areas.")
        return value

    def validate(self, attrs):
        errors: dict = {}
        code = attrs["country_code"]
        if code == "PK" and not CNIC_RE.match(attrs["rep_national_id"]):
            errors["rep_national_id"] = "Use the CNIC format XXXXX-XXXXXXX-X."
        expiry = attrs.get("registration_expiry_date")
        if expiry and expiry < attrs["registration_date"]:
            errors["registration_expiry_date"] = "Expiry cannot be before the registration date."
        try:
            attrs["admin1"], attrs["admin2"] = resolve_area(code, attrs["admin1"], attrs.get("admin2"))
        except serializers.ValidationError as exc:
            errors.update(exc.detail if isinstance(exc.detail, dict) else {"admin1": exc.detail})
        areas = []
        seen = set()
        for index, raw in enumerate(attrs["service_areas"]):
            item = ServiceAreaInputSerializer(
                data=raw if isinstance(raw, dict) else {}, context={"default_country": code}
            )
            if not item.is_valid():
                errors[f"service_areas[{index}]"] = item.errors
                continue
            key = (item.validated_data["admin1"].pk, getattr(item.validated_data["admin2"], "pk", None))
            if key not in seen:
                seen.add(key)
                areas.append(item.validated_data)
        if errors:
            raise serializers.ValidationError(errors)
        attrs["service_areas"] = areas
        attrs["country"] = country_name(code)
        return attrs

    def ngo_fields(self) -> dict:
        data = dict(self.validated_data)
        data.pop("service_areas")
        data.pop("declaration_accepted")
        data["declaration_accepted_at"] = timezone.now()
        return data


# ── Read shapes ─────────────────────────────────────────────────────────────


class ServiceAreaSerializer(serializers.ModelSerializer):
    admin1_name = serializers.CharField(source="admin1.name", read_only=True)
    admin2_name = serializers.SerializerMethodField()
    label = serializers.SerializerMethodField()

    class Meta:
        model = NgoServiceArea
        fields = ["id", "country_code", "admin1", "admin1_name", "admin2", "admin2_name", "label", "is_active"]
        read_only_fields = fields

    def get_admin2_name(self, obj) -> str | None:
        return area_label(obj.admin2)

    def get_label(self, obj) -> str:
        return f"{obj.admin2.name}, {obj.admin1.name}" if obj.admin2 else f"{obj.admin1.name} (whole province)"


class NgoDocumentSerializer(serializers.ModelSerializer):
    type = serializers.CharField(source="doc_type", read_only=True)
    type_label = serializers.CharField(source="get_doc_type_display", read_only=True)
    file_name = serializers.CharField(source="asset.original_filename", read_only=True)
    size_bytes = serializers.IntegerField(source="asset.size_bytes", read_only=True)
    mime_type = serializers.CharField(source="asset.mime_type", read_only=True)
    required = serializers.SerializerMethodField()

    class Meta:
        model = NgoDocument
        fields = [
            "id",
            "type",
            "type_label",
            "required",
            "file_name",
            "size_bytes",
            "mime_type",
            "status",
            "rejection_reason",
            "reviewed_at",
            "created_at",
        ]
        read_only_fields = fields

    def get_required(self, obj) -> bool:
        return obj.doc_type in NgoDocument.REQUIRED_TYPES


class InfoRequestSerializer(serializers.ModelSerializer):
    at = serializers.DateTimeField(source="created_at", read_only=True)
    requested_by_email = serializers.CharField(source="requested_by.email", read_only=True, default=None)

    class Meta:
        model = NgoInfoRequest
        fields = ["id", "message", "at", "requested_by_email", "email_status"]
        read_only_fields = fields


def _status_group(status: str) -> str:
    return {
        Ngo.STATUS_PENDING: "pending",
        Ngo.STATUS_UNDER_REVIEW: "pending",
        Ngo.STATUS_VERIFIED: "approved",
        Ngo.STATUS_REJECTED: "rejected",
        Ngo.STATUS_SUSPENDED: "suspended",
    }[status]


class NgoListSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    group = serializers.SerializerMethodField()
    location = serializers.SerializerMethodField()
    submitted_at = serializers.DateTimeField(source="created_at", read_only=True)
    badge = serializers.CharField(read_only=True, allow_null=True)

    class Meta:
        model = Ngo
        fields = [
            "id",
            "name",
            "email",
            "registration_number",
            "location",
            "status",
            "status_label",
            "group",
            "badge",
            "submitted_at",
            "reviewed_at",
            "verified_at",
        ]
        read_only_fields = fields

    def get_group(self, obj) -> str:
        return _status_group(obj.status)

    def get_location(self, obj) -> str:
        return ", ".join(p for p in (area_label(obj.admin2), area_label(obj.admin1)) if p)


class NgoDetailSerializer(serializers.ModelSerializer):
    """The console's review page, in the frontend's NgoApplication shape
    (``organization`` / ``legal`` / ``representative`` groups)."""

    status_label = serializers.CharField(source="get_status_display", read_only=True)
    group = serializers.SerializerMethodField()
    badge = serializers.CharField(read_only=True, allow_null=True)
    submitted_at = serializers.DateTimeField(source="created_at", read_only=True)
    organization = serializers.SerializerMethodField()
    legal = serializers.SerializerMethodField()
    representative = serializers.SerializerMethodField()
    documents = NgoDocumentSerializer(many=True, read_only=True)
    info_requests = InfoRequestSerializer(many=True, read_only=True)
    service_areas = serializers.SerializerMethodField()
    available_actions = serializers.SerializerMethodField()
    reason_required_actions = serializers.SerializerMethodField()
    unverified_required_documents = serializers.SerializerMethodField()
    reviewed_by_email = serializers.CharField(source="reviewed_by.email", read_only=True, default=None)
    admin_user = serializers.SerializerMethodField()

    class Meta:
        model = Ngo
        fields = [
            "id",
            "status",
            "status_label",
            "group",
            "badge",
            "status_reason",
            "submitted_at",
            "reviewed_at",
            "reviewed_by_email",
            "verified_at",
            "declaration_accepted_at",
            "organization",
            "legal",
            "representative",
            "documents",
            "info_requests",
            "service_areas",
            "available_actions",
            "reason_required_actions",
            "unverified_required_documents",
            "admin_user",
        ]
        read_only_fields = fields

    def get_group(self, obj) -> str:
        return _status_group(obj.status)

    def get_organization(self, obj) -> dict:
        return {
            "name": obj.name,
            "email": obj.email,
            "phone": obj.phone,
            "website": obj.website,
            "country_code": obj.country_code,
            "country": obj.country,
            "admin1": obj.admin1_id,
            "province": area_label(obj.admin1),
            "admin2": obj.admin2_id,
            "district": area_label(obj.admin2),
            "address": obj.address,
        }

    def get_legal(self, obj) -> dict:
        return {
            "authority": obj.registration_authority,
            "type": obj.registration_type,
            "registration_number": obj.registration_number,
            "registration_date": obj.registration_date,
            "expiry_date": obj.registration_expiry_date,
            "ntn": obj.ntn,
        }

    def get_representative(self, obj) -> dict:
        return {
            "name": obj.rep_name,
            "national_id": obj.rep_national_id,
            "designation": obj.rep_designation,
            "email": obj.rep_email,
            "phone": obj.rep_phone,
        }

    def get_service_areas(self, obj) -> list:
        rows = obj.service_areas.filter(is_active=True).select_related("admin1", "admin2")
        return ServiceAreaSerializer(rows, many=True).data

    def get_available_actions(self, obj) -> list[str]:
        return review.available_actions(obj.status)

    def get_reason_required_actions(self, obj) -> list[str]:
        return sorted(review.REASON_REQUIRED)

    def get_unverified_required_documents(self, obj) -> list[str]:
        return review.unverified_required_documents(obj)

    def get_admin_user(self, obj) -> dict | None:
        user = obj.admin_user
        if user is None:
            return None
        return {"id": str(user.pk), "email": user.email, "requires_password_reset": user.requires_password_reset}


class NgoProfileSerializer(serializers.ModelSerializer):
    """``GET /api/ngo/profile/`` -- the NGO's own header card in its portal."""

    badge = serializers.CharField(read_only=True, allow_null=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    province = serializers.SerializerMethodField()
    district = serializers.SerializerMethodField()

    class Meta:
        model = Ngo
        fields = [
            "id",
            "name",
            "email",
            "phone",
            "website",
            "country_code",
            "province",
            "district",
            "address",
            "registration_number",
            "status",
            "status_label",
            "badge",
            "verified_at",
        ]
        read_only_fields = fields

    def get_province(self, obj) -> str | None:
        return area_label(obj.admin1)

    def get_district(self, obj) -> str | None:
        return area_label(obj.admin2)


class NgoProfileUpdateSerializer(ValidatedFieldsMixin, serializers.Serializer):
    """The contact details an NGO admin may change themselves (Phase 10B)."""

    field_rules = {"email": "email", "phone": "phone", "address": "address_line"}

    email = serializers.EmailField(max_length=254, required=False)
    phone = serializers.CharField(max_length=20, required=False)
    website = serializers.URLField(max_length=200, required=False, allow_blank=True)
    address = serializers.CharField(max_length=255, required=False)


class DecisionInputSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, default="", max_length=review.NOTE_MAX_LENGTH)


class DocumentRejectSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default="", max_length=review.NOTE_MAX_LENGTH)


class InfoRequestInputSerializer(serializers.Serializer):
    message = serializers.CharField(required=False, allow_blank=True, default="", max_length=review.NOTE_MAX_LENGTH)


# ── Members ─────────────────────────────────────────────────────────────────


class MemberSerializer(serializers.ModelSerializer):
    role = serializers.CharField(source="role_code", read_only=True)
    role_name = serializers.CharField(source="role.name", read_only=True, default=None)
    invite_pending = serializers.BooleanField(source="requires_password_reset", read_only=True)

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "first_name",
            "last_name",
            "phone",
            "role",
            "role_name",
            "is_active",
            "invite_pending",
            "last_login",
            "created_at",
        ]
        read_only_fields = fields


class MemberInviteSerializer(ValidatedFieldsMixin, serializers.Serializer):
    field_rules = {"email": "email", "first_name": "person_name", "last_name": "person_name", "phone": "phone"}

    email = serializers.EmailField(max_length=254)
    first_name = serializers.CharField(max_length=60)
    last_name = serializers.CharField(max_length=60, required=False, allow_blank=True, default="")
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    # Phase 21 (design X4): the NGO admin also invites field workers, who
    # use only the field app (their invitation opens the app).
    role = serializers.ChoiceField(
        choices=["ngo_coordinator", "ngo_admin", "ngo_field_worker"], default="ngo_coordinator"
    )


class ServiceAreaCreateSerializer(serializers.Serializer):
    country_code = serializers.CharField(max_length=2, required=False, allow_blank=True)
    admin1 = serializers.IntegerField()
    admin2 = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, attrs):
        item = ServiceAreaInputSerializer(data=attrs, context=self.context)
        item.is_valid(raise_exception=True)
        return item.validated_data


__all__ = ["BADGE_TEXT"]
