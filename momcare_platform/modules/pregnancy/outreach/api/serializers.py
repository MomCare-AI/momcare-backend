"""Camp, programme and beneficiary payloads and inputs (Phase 10B).

Built field by field. A beneficiary carries her name and area only while she
consents to the NGO band programme (D22, read live); nothing clinical, no
patient, pregnancy or account id anywhere.
"""

from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from momcare_platform.core.common.validators import ValidatedFieldsMixin
from momcare_platform.modules.pregnancy.outreach import services
from momcare_platform.modules.pregnancy.outreach.models import Beneficiary, HealthCamp, Programme

MAX_LIST_ITEMS = 30


def _area(row) -> dict:
    admin1, admin2 = row.admin1, row.admin2
    return {
        "country_code": row.country_code,
        "admin1": row.admin1_id,
        "province": admin1.name if admin1 is not None else None,
        "admin2": row.admin2_id,
        "district": admin2.name if admin2 is not None else None,
        "label": ", ".join(a.name for a in (admin2, admin1) if a is not None) or None,
    }


def _num(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def camp_payload(camp: HealthCamp, *, coordinators: list | None = None) -> dict:
    body = {
        "id": str(camp.pk),
        "title": camp.title,
        "description": camp.description,
        "services": camp.services,
        "starts_at": camp.starts_at,
        "ends_at": camp.ends_at,
        "area": _area(camp),
        "address": camp.address,
        "latitude": _num(camp.latitude),
        "longitude": _num(camp.longitude),
        "resources": camp.resources,
        "expected_attendance": camp.expected_attendance,
        "actual_attendance": camp.actual_attendance,
        "status": camp.status,
        "status_label": camp.get_status_display(),
        "status_note": camp.status_note,
        "programme_id": str(camp.programme_id) if camp.programme_id else None,
        "created_at": camp.created_at,
    }
    if coordinators is not None:
        body["coordinators"] = coordinators
    return body


def public_camp_payload(camp: HealthCamp, *, ngo, distance: float | None) -> dict:
    """Her app's view: where, when, what is offered, who runs it. Nothing
    about the NGO's staff, resources or attendance."""
    return {
        "id": str(camp.pk),
        "title": camp.title,
        "description": camp.description,
        "services": camp.services,
        "starts_at": camp.starts_at,
        "ends_at": camp.ends_at,
        "area": _area(camp),
        "address": camp.address,
        "latitude": _num(camp.latitude),
        "longitude": _num(camp.longitude),
        "distance_km": round(distance, 1) if distance is not None else None,
        "ngo": {"id": str(ngo.pk), "name": ngo.name, "badge": ngo.badge, "phone": ngo.phone},
    }


class _ResourceSerializer(serializers.Serializer):
    item = serializers.CharField(max_length=80)
    quantity = serializers.IntegerField(min_value=0, max_value=100000, required=False, allow_null=True)


class CampSerializer(ValidatedFieldsMixin, serializers.Serializer):
    field_rules = {"title": "label", "address": "address_line"}

    title = serializers.CharField(max_length=150)
    description = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    services = serializers.ListField(
        child=serializers.CharField(max_length=80), required=False, default=list, max_length=MAX_LIST_ITEMS
    )
    starts_at = serializers.DateTimeField()
    ends_at = serializers.DateTimeField()
    country_code = serializers.CharField(max_length=2, required=False, allow_blank=True, default="")
    admin1 = serializers.IntegerField()
    admin2 = serializers.IntegerField(required=False, allow_null=True)
    address = serializers.CharField(max_length=255)
    latitude = serializers.DecimalField(
        max_digits=9, decimal_places=6, min_value=Decimal(-90), max_value=Decimal(90), required=False, allow_null=True
    )
    longitude = serializers.DecimalField(
        max_digits=9,
        decimal_places=6,
        min_value=Decimal(-180),
        max_value=Decimal(180),
        required=False,
        allow_null=True,
    )
    resources = _ResourceSerializer(many=True, required=False, default=list)
    expected_attendance = serializers.IntegerField(min_value=0, max_value=100000, required=False, default=0)
    coordinators = serializers.ListField(
        child=serializers.UUIDField(), required=False, default=list, max_length=MAX_LIST_ITEMS
    )
    programme = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, attrs):
        starts, ends = attrs.get("starts_at"), attrs.get("ends_at")
        if starts is not None and ends is not None and ends <= starts:
            raise serializers.ValidationError({"ends_at": "The camp must end after it starts."})
        if ends is not None and starts is not None and (ends - starts).days > 14:
            raise serializers.ValidationError({"ends_at": "A camp runs for at most 14 days."})
        if (attrs.get("latitude") is None) != (attrs.get("longitude") is None) and (
            "latitude" in attrs or "longitude" in attrs
        ):
            raise serializers.ValidationError({"longitude": "Send latitude and longitude together."})
        if "services" in attrs or not self.partial:
            # Only when sent: a PATCH of the title alone emptied the camp's services.
            attrs["services"] = [s.strip() for s in attrs.get("services", []) if s and s.strip()]
        return attrs


class CompleteCampSerializer(serializers.Serializer):
    actual_attendance = serializers.IntegerField(min_value=0, max_value=100000)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


# ── Programmes ──────────────────────────────────────────────────────────────


def programme_payload(programme: Programme, *, progress: dict | None = None) -> dict:
    body = {
        "id": str(programme.pk),
        "name": programme.name,
        "description": programme.description,
        "funder": programme.funder,
        "starts_on": programme.starts_on,
        "ends_on": programme.ends_on,
        "targets": {
            "beneficiaries": programme.target_beneficiaries,
            "bands": programme.target_bands,
            "camps": programme.target_camps,
        },
        "status": programme.status,
        "status_label": programme.get_status_display(),
        "closed_at": programme.closed_at,
        "created_at": programme.created_at,
    }
    if progress is not None:
        body["progress"] = progress
    return body


class ProgrammeSerializer(ValidatedFieldsMixin, serializers.Serializer):
    field_rules = {"name": "label"}

    name = serializers.CharField(max_length=150)
    description = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    funder = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    starts_on = serializers.DateField()
    ends_on = serializers.DateField(required=False, allow_null=True)
    target_beneficiaries = serializers.IntegerField(min_value=0, max_value=1000000, required=False, allow_null=True)
    target_bands = serializers.IntegerField(min_value=0, max_value=1000000, required=False, allow_null=True)
    target_camps = serializers.IntegerField(min_value=0, max_value=100000, required=False, allow_null=True)

    def validate(self, attrs):
        starts, ends = attrs.get("starts_on"), attrs.get("ends_on")
        if starts is not None and ends is not None and ends < starts:
            raise serializers.ValidationError({"ends_on": "The programme must end after it starts."})
        return attrs


# ── Beneficiaries ───────────────────────────────────────────────────────────


def beneficiary_page(beneficiaries) -> tuple:
    """What every row of one list page needs, read once: her consent answers
    (the band programme's snapshot) and the bands held."""
    from momcare_platform.modules.pregnancy.bands.services import consent_snapshot  # noqa: PLC0415

    beneficiaries = list(beneficiaries)
    snapshot = consent_snapshot(applications=[b.band_application for b in beneficiaries])
    return snapshot, services.bands_held(b.band_application_id for b in beneficiaries)


def beneficiary_payload(beneficiary: Beneficiary, page: tuple | None = None) -> dict:
    from momcare_platform.modules.pregnancy.bands.services import applicant_visible  # noqa: PLC0415

    snapshot, held = page if page is not None else (None, None)
    visible = applicant_visible(beneficiary.band_application, snapshot)
    return {
        "id": str(beneficiary.pk),
        "programme": {"id": str(beneficiary.programme_id), "name": beneficiary.programme.name},
        "band_application_id": str(beneficiary.band_application_id),
        # Her identity and area only while she consents (D22).
        "consent_active": visible,
        "name": beneficiary.name if visible else None,
        "area": _area(beneficiary) if visible else None,
        "eligibility": beneficiary.eligibility,
        "eligibility_label": beneficiary.get_eligibility_display(),
        "eligibility_notes": beneficiary.eligibility_notes,
        "band_serial": services.band_held(beneficiary, held) if visible else None,
        "enrolled_at": beneficiary.enrolled_at,
        "is_active": beneficiary.is_active,
        "exited_at": beneficiary.exited_at,
        "exit_reason": beneficiary.exit_reason,
    }


class EnrolSerializer(serializers.Serializer):
    programme = serializers.UUIDField()
    band_application = serializers.UUIDField()
    eligibility = serializers.ChoiceField(choices=Beneficiary.ELIGIBILITY_CHOICES, default=Beneficiary.ELIGIBLE)
    eligibility_notes = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class BeneficiaryUpdateSerializer(serializers.Serializer):
    eligibility = serializers.ChoiceField(choices=Beneficiary.ELIGIBILITY_CHOICES, required=False)
    eligibility_notes = serializers.CharField(max_length=500, required=False, allow_blank=True)
