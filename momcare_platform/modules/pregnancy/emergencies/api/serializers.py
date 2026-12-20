"""Emergency payloads and inputs (Phase 10B).

Three views of one case, each built field by field so it is obvious what leaves:

- **NGO** (``ngo_case_payload``): area, coarse severity, status, timings and
  destination hospital; *with an active access grant only*, her location and
  callback number. Never her name, a patient / pregnancy / alert id, a reading,
  a risk level or a note -- a test walks every NGO response for such keys.
- **Hospital** (``hospital_case_payload``): its own patient (name and id), the
  alert it came from, who responded and every step.
- **Her app** (``my_case_payload``): status, the responding NGO's name, the
  ambulance and its expected arrival.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.utils import timezone
from rest_framework import serializers

from momcare_platform.core.common.serializer_fields import CoordinateField, latitude_field, longitude_field
from momcare_platform.core.common.validators import ValidatedFieldsMixin
from momcare_platform.modules.pregnancy.emergencies import services, tracking
from momcare_platform.modules.pregnancy.emergencies.models import (
    SEVERITY_CHOICES,
    SEVERITY_CRITICAL,
    Ambulance,
    CoordinationNote,
    CrewMember,
    EmergencyCase,
    EmergencyContact,
    EmergencyEvent,
)

# ── Shared pieces ───────────────────────────────────────────────────────────

_UNSET = object()


def prime_page(cases: list[EmergencyCase], *, ngo_id=None) -> None:
    """Read, once for a whole list page, what each payload otherwise reads per
    case (her contact row, the NGO's name, the vehicle, the offer count, the
    latest fix and, for an NGO, its live grant), and leave it on the rows.
    Each read runs exactly as the per-case one does (the caller's RLS, or the
    same narrow bypass), so a page shows what its rows' detail views show.
    Before this a page of 20 cases ran over 200 queries."""
    from django.db.models import Count  # noqa: PLC0415

    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.emergencies.models import (  # noqa: PLC0415
        AmbulancePosition,
        EmergencyAccessGrant,
        EmergencyOffer,
    )

    if not cases:
        return
    ids = [case.pk for case in cases]
    if ngo_id is None:
        contact_ids = ids
        with bypass_rls():
            names = dict(
                Ngo.objects.filter(pk__in={c.owner_ngo_id for c in cases if c.owner_ngo_id}).values_list("id", "name")
            )
            vehicles = {
                a.pk: a for a in Ambulance.objects.filter(pk__in={c.ambulance_id for c in cases if c.ambulance_id})
            }
            offers = dict(
                EmergencyOffer.objects.filter(case_id__in=ids)
                .values("case_id")
                .annotate(n=Count("id"))
                .values_list("case_id", "n")
            )
        for case in cases:
            _stash(
                case,
                ngo_name=names.get(case.owner_ngo_id, "") if case.owner_ngo_id else "",
                ambulance=vehicles.get(case.ambulance_id) if case.ambulance_id else None,
                offer_count=offers.get(case.pk, 0),
            )
    else:
        owned = [c.pk for c in cases if c.owner_ngo_id == ngo_id]
        grants: dict = {}
        for grant in EmergencyAccessGrant.objects.filter(
            case_id__in=owned, ngo_id=ngo_id, revoked_at__isnull=True, expires_at__gt=timezone.now()
        ).order_by("case_id", "-granted_at"):
            grants.setdefault(grant.case_id, grant)
        for case in cases:
            _stash(case, grant=grants.get(case.pk))
        contact_ids = list(grants)
    contacts = {c.case_id: c for c in EmergencyContact.objects.filter(case_id__in=contact_ids)}
    moving = [c.pk for c in cases if c.status in c.VEHICLE_STATUSES]
    positions = {
        p.case_id: p
        for p in AmbulancePosition.objects.filter(case_id__in=moving)
        .order_by("case_id", "-recorded_at")
        .distinct("case_id")
    }
    for case in cases:
        _stash(case, contact=contacts.get(case.pk))
        _stash(case, position=positions.get(case.pk))


def _stash(case: EmergencyCase, **values) -> None:
    vars(case).setdefault("_page", {}).update(values)


def _primed(case: EmergencyCase, name: str, read):
    value = vars(case).get("_page", {}).get(name, _UNSET)
    return read() if value is _UNSET else value


def area_payload(case_or_row) -> dict:
    admin1, admin2 = case_or_row.admin1, case_or_row.admin2
    return {
        "country_code": case_or_row.country_code or None,
        "admin1": case_or_row.admin1_id,
        "province": admin1.name if admin1 is not None else None,
        "admin2": case_or_row.admin2_id,
        "district": admin2.name if admin2 is not None else None,
        "label": ", ".join(a.name for a in (admin2, admin1) if a is not None) or None,
    }


def _num(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def location_payload(contact: EmergencyContact | None) -> dict | None:
    if contact is None:
        return None
    return {
        "latitude": _num(contact.latitude),
        "longitude": _num(contact.longitude),
        "accuracy_m": contact.accuracy_m,
        "address": contact.address or None,
        "updated_at": contact.location_updated_at,
    }


def timings_payload(case: EmergencyCase) -> dict:
    return {
        "requested_at": case.requested_at,
        "accepted_at": case.accepted_at,
        "dispatched_at": case.dispatched_at,
        "en_route_at": case.en_route_at,
        "arrived_at": case.arrived_at,
        "handed_over_at": case.handed_over_at,
        "closed_at": case.closed_at,
        "cancelled_at": case.cancelled_at,
    }


def response_times_payload(case: EmergencyCase) -> dict:
    return {
        "seconds_to_accept": case.seconds_to_accept,
        "seconds_to_dispatch": case.seconds_to_dispatch,
        "seconds_to_arrive": case.seconds_to_arrive,
        "seconds_to_handover": case.seconds_to_handover,
    }


def event_payload(event: EmergencyEvent) -> dict:
    return {
        "id": str(event.pk),
        "at": event.created_at,
        "type": event.event_type,
        "type_label": event.get_event_type_display(),
        "side": event.side,
        "from_status": event.from_status or None,
        "to_status": event.to_status or None,
        "note": event.note,
    }


def ambulance_brief(ambulance: Ambulance | None) -> dict | None:
    if ambulance is None:
        return None
    return {
        "id": str(ambulance.pk),
        "registration_number": ambulance.registration_number,
        "vehicle_type": ambulance.vehicle_type,
        "vehicle_type_label": ambulance.get_vehicle_type_display(),
    }


def _eta_minutes(case: EmergencyCase) -> int | None:
    if case.eta_at is None or case.status not in (case.STATUS_ACCEPTED, case.STATUS_DISPATCHED, case.STATUS_EN_ROUTE):
        return None
    return max(0, int((case.eta_at - timezone.now()).total_seconds() // 60))


def _base(case: EmergencyCase) -> dict[str, Any]:
    return {
        "id": str(case.pk),
        "source": case.source,
        "status": case.status,
        "status_label": case.get_status_display(),
        "severity": case.severity,
        "severity_label": case.get_severity_display(),
        "area": area_payload(case),
        "destination_hospital": (
            {"id": str(case.destination_organization_id), "name": case.destination_name}
            if case.destination_organization_id
            else None
        ),
        "eta_at": case.eta_at,
        "eta_minutes": _eta_minutes(case),
        # Phase 22: "" = set by a person; else the routing provider that
        # computed it from the ambulance's latest position.
        "eta_provider": case.eta_provider or None,
        "transport_escalated_at": case.transport_escalated_at,
        "timings": timings_payload(case),
        "response_times": response_times_payload(case),
        "cancelled_by": case.cancelled_by_side or None,
        "cancel_reason": case.cancel_reason or None,
        "outcome_note": case.outcome_note or None,
    }


# ── NGO view ────────────────────────────────────────────────────────────────


def ngo_case_payload(case: EmergencyCase, ngo_id, *, events: bool = False) -> dict:
    """What an NGO may see. Location and callback number only through an
    active grant -- checked here *and* by the contact table's RLS policy."""
    body = _base(case)
    is_owner = case.owner_ngo_id == ngo_id
    grant = _primed(case, "grant", lambda: services.active_grant(case, ngo_id)) if is_owner else None
    contact = (
        _primed(case, "contact", lambda: EmergencyContact.objects.filter(case=case).first())
        if grant is not None
        else None
    )
    body.update(
        {
            "is_owner": is_owner,
            "ambulance": ambulance_brief(case.ambulance) if is_owner else None,
            "access": {
                "active": grant is not None,
                "expires_at": grant.expires_at if grant is not None else None,
            },
            "location": location_payload(contact),
            "callback_phone": (contact.callback_phone or None) if contact is not None else None,
            # Phase 22: the live ETA (owner only; the fixes are read through the
            # same grant as her location) and the referral it was opened from.
            "eta": (
                tracking.eta_for(
                    case, position=_primed(case, "position", lambda: tracking.latest_position(case)), pickup=contact
                )
                if grant is not None and case.status in case.VEHICLE_STATUSES
                else None
            ),
            "community_referral_id": str(case.community_referral_id) if case.community_referral_id else None,
        }
    )
    if not is_owner:
        # Before accepting, an NGO sees enough to decide: where, how urgent,
        # when, which hospital. Nothing about responses or outcomes.
        for key in ("cancelled_by", "cancel_reason", "outcome_note", "transport_escalated_at"):
            body[key] = None
    if events and is_owner:
        # Other NGOs' declines are theirs; the owner sees the case's own steps.
        rows = case.events.all().order_by("created_at", "id")
        body["events"] = [
            event_payload(e) for e in rows if e.ngo_id in (None, ngo_id) and e.event_type != EmergencyEvent.TYPE_ROUTED
        ]
    return body


# ── Hospital view ───────────────────────────────────────────────────────────


def hospital_case_payload(case: EmergencyCase, *, events: bool = False) -> dict:
    body = _base(case)
    contact = _primed(case, "contact", lambda: EmergencyContact.objects.filter(case=case).first())
    patient = case.patient
    body.update(
        {
            "patient": {"id": str(patient.pk), "name": patient.full_name} if patient is not None else None,
            "alert_id": str(case.alert_id) if case.alert_id else None,
            "responder": (
                {
                    "ngo_id": str(case.owner_ngo_id),
                    "name": _primed(case, "ngo_name", lambda: services.ngo_name(case.owner_ngo_id)),
                }
                if case.owner_ngo_id
                else None
            ),
            "ambulance": ambulance_brief(_primed(case, "ambulance", lambda: _ambulance(case))),
            "location": location_payload(contact),
            "callback_phone": (contact.callback_phone or None) if contact is not None else None,
            "location_consent": {
                "basis": case.location_consent_basis,
                "label": case.get_location_consent_basis_display(),
                "at": case.location_consent_at,
            },
            "offered_to_ngos": _primed(case, "offer_count", lambda: _offer_count(case)),
            "community_referral_id": str(case.community_referral_id) if case.community_referral_id else None,
        }
    )
    # Phase 22: the ETA and the latest fix while the vehicle is committed (the
    # position table's policy admits the case's hospital only then); never the
    # history of fixes.
    position = (
        _primed(case, "position", lambda: tracking.latest_position(case))
        if case.status in case.VEHICLE_STATUSES
        else None
    )
    eta = tracking.eta_for(case, position=position, pickup=contact)
    if eta is not None:
        eta["ambulance_position"] = (
            {
                "latitude": float(position.latitude),
                "longitude": float(position.longitude),
                "accuracy_m": position.accuracy_m,
                "recorded_at": position.recorded_at,
            }
            if position is not None
            else None
        )
    body["eta"] = eta
    if events:
        body["events"] = [event_payload(e) for e in case.events.all().order_by("created_at", "id")]
    return body


def _ambulance(case: EmergencyCase) -> Ambulance | None:
    """The vehicle row belongs to the NGO (RLS hides it from a hospital or her
    app); read by id under the bypass, and only the brief fields leave."""
    if case.ambulance_id is None:
        return None
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

    with bypass_rls():
        return Ambulance.objects.filter(pk=case.ambulance_id).first()


def _offer_count(case: EmergencyCase) -> int:
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.emergencies.models import EmergencyOffer  # noqa: PLC0415

    with bypass_rls():
        return EmergencyOffer.objects.filter(case=case).count()


# ── Her app ─────────────────────────────────────────────────────────────────


def my_case_payload(case: EmergencyCase) -> dict:
    """Caller holds the bypass (her own case, keyed on her account)."""
    contact = EmergencyContact.objects.filter(case=case).first()
    return {
        "id": str(case.pk),
        "status": case.status,
        "status_label": case.get_status_display(),
        "is_open": case.is_open,
        "source": case.source,
        "responder": {"name": services.ngo_name(case.owner_ngo_id)} if case.owner_ngo_id else None,
        "ambulance": ambulance_brief(_ambulance(case)),
        "eta_at": case.eta_at,
        "eta_minutes": _eta_minutes(case),
        "eta_provider": case.eta_provider or None,
        # Phase 22: time, distance, provider and the last fix's age.
        "eta": tracking.eta_for(
            case,
            position=tracking.latest_position(case) if case.status in case.VEHICLE_STATUSES else None,
            pickup=contact,
        ),
        # 21 Dec 2026: where the ambulance coming to her is -- its latest fix
        # only, never its track (tracking.her_ambulance_position).
        "ambulance_position": tracking.her_ambulance_position(case),
        "destination_hospital": case.destination_name or None,
        "hospital_asked_to_arrange_transport": case.transport_escalated_at is not None,
        "location_shared": location_payload(contact),
        "callback_phone": (contact.callback_phone or None) if contact is not None else None,
        "location_consent": case.location_consent_basis,
        "timings": timings_payload(case),
        "cancel_reason": case.cancel_reason or None,
    }


# ── Ambulances and crews ────────────────────────────────────────────────────


def ambulance_payload(ambulance: Ambulance, *, busy_ids: set) -> dict:
    return {
        "id": str(ambulance.pk),
        "registration_number": ambulance.registration_number,
        "vehicle_type": ambulance.vehicle_type,
        "vehicle_type_label": ambulance.get_vehicle_type_display(),
        "capacity": ambulance.capacity,
        "status": services.ambulance_display_status(ambulance, busy_ids=busy_ids),
        "base_area": {
            "country_code": ambulance.country_code,
            "admin1": ambulance.base_admin1_id,
            "province": ambulance.base_admin1.name if ambulance.base_admin1 is not None else None,
            "admin2": ambulance.base_admin2_id,
            "district": ambulance.base_admin2.name if ambulance.base_admin2 is not None else None,
        },
        "base_address": ambulance.base_address,
        "remarks": ambulance.remarks,
        "is_active": ambulance.is_active,
        "crew": [crew_payload(c) for c in ambulance.crew.all() if c.is_active],
        "created_at": ambulance.created_at,
    }


def crew_payload(member: CrewMember) -> dict:
    return {
        "id": str(member.pk),
        "name": member.name,
        "role": member.role,
        "role_label": member.get_role_display(),
        "phone": member.phone,
        "ambulance_id": str(member.ambulance_id) if member.ambulance_id else None,
        # Phase 22: the field-worker account whose app posts this crew
        # member's ambulance positions (None: the crew does not sign in).
        "user": (
            {"id": str(member.user.pk), "name": member.user.full_name or member.user.email}
            if member.user is not None
            else None
        ),
        "is_active": member.is_active,
    }


class AmbulanceSerializer(ValidatedFieldsMixin, serializers.Serializer):
    field_rules = {"registration_number": "registration_number", "base_address": "address_line"}

    registration_number = serializers.CharField(max_length=40)
    vehicle_type = serializers.ChoiceField(choices=Ambulance.TYPE_CHOICES, default=Ambulance.TYPE_BLS)
    capacity = serializers.IntegerField(min_value=1, max_value=20, default=1)
    status = serializers.ChoiceField(choices=Ambulance.STORED_STATUS_CHOICES, default=Ambulance.STATUS_AVAILABLE)
    country_code = serializers.CharField(max_length=2, required=False, allow_blank=True, default="")
    base_admin1 = serializers.IntegerField(required=False, allow_null=True)
    base_admin2 = serializers.IntegerField(required=False, allow_null=True)
    base_address = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    remarks = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class CrewSerializer(ValidatedFieldsMixin, serializers.Serializer):
    field_rules = {"name": "person_name", "phone": "phone"}

    name = serializers.CharField(max_length=120)
    role = serializers.ChoiceField(choices=CrewMember.ROLE_CHOICES, default=CrewMember.ROLE_DRIVER)
    phone = serializers.CharField(max_length=20)
    ambulance = serializers.UUIDField(required=False, allow_null=True)
    # Phase 22: an active account of the same NGO (a field worker).
    user = serializers.UUIDField(required=False, allow_null=True)


# ── Inputs ──────────────────────────────────────────────────────────────────


class LocationInputMixin(serializers.Serializer):
    # Her phone's fix as it sends it (7+ decimals), rounded to the column's 6.
    latitude = latitude_field(required=False, allow_null=True)
    longitude = longitude_field(required=False, allow_null=True)
    accuracy_m = serializers.IntegerField(min_value=0, max_value=100000, required=False, allow_null=True)
    address = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if (attrs.get("latitude") is None) != (attrs.get("longitude") is None):
            raise serializers.ValidationError({"longitude": "Send latitude and longitude together."})
        return attrs


class SosSerializer(ValidatedFieldsMixin, LocationInputMixin):
    field_rules = {"callback_phone": "phone"}

    # The app's "SOS shares your location with responders" screen.
    location_sharing_acknowledged = serializers.BooleanField(default=False)
    callback_phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    country_code = serializers.CharField(max_length=2, required=False, allow_blank=True, default="")
    admin1 = serializers.IntegerField(required=False, allow_null=True)
    admin2 = serializers.IntegerField(required=False, allow_null=True)


class CaseRequestSerializer(ValidatedFieldsMixin, LocationInputMixin):
    field_rules = {"callback_phone": "phone"}

    patient = serializers.UUIDField()
    alert = serializers.UUIDField(required=False, allow_null=True)
    severity = serializers.ChoiceField(choices=SEVERITY_CHOICES)
    consent_confirmed = serializers.BooleanField(default=False)
    callback_phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")


class ReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class NoteSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class AdvanceSerializer(serializers.Serializer):
    ambulance = serializers.UUIDField(required=False, allow_null=True)
    eta_minutes = serializers.IntegerField(min_value=0, max_value=services.MAX_ETA_MINUTES, required=False)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class EtaSerializer(serializers.Serializer):
    eta_minutes = serializers.IntegerField(min_value=0, max_value=services.MAX_ETA_MINUTES)


class DestinationSerializer(serializers.Serializer):
    organization = serializers.UUIDField()


# ── Coordination notes ──────────────────────────────────────────────────────


def note_payload(note: CoordinationNote) -> dict:
    return {
        "id": str(note.pk),
        "case_id": str(note.case_id) if note.case_id else None,
        "band_loan_id": str(note.band_loan_id) if note.band_loan_id else None,
        "side": note.side,
        "author_name": note.author_name,
        "body": note.body,
        "created_at": note.created_at,
    }


class NoteCreateSerializer(serializers.Serializer):
    case = serializers.UUIDField(required=False, allow_null=True)
    band_loan = serializers.UUIDField(required=False, allow_null=True)
    band = serializers.UUIDField(required=False, allow_null=True)
    body = serializers.CharField(max_length=2000)

    def validate_body(self, value):
        if not value.strip():
            raise serializers.ValidationError("Write the note.")
        return value.strip()

    def validate(self, attrs):
        given = [k for k in ("case", "band_loan", "band") if attrs.get(k)]
        if len(given) != 1:
            raise serializers.ValidationError({"case": "Name exactly one emergency case or one band loan."})
        return attrs


# ── Phase 22: positions, the NGO-raised case, rota, training ────────────────


def _client_time(value):
    from momcare_platform.core.common import sync  # noqa: PLC0415

    problem = sync.check_client_time(value)
    if problem:
        raise serializers.ValidationError(problem)
    return value


class PositionSerializer(serializers.Serializer):
    """One fix in a positions batch (``{items: [...]}``, X7: each with the
    app's ``client_id``)."""

    client_id = serializers.UUIDField()
    latitude = CoordinateField(min_value=-90, max_value=90)
    longitude = CoordinateField(min_value=-180, max_value=180)
    accuracy_m = serializers.IntegerField(min_value=0, max_value=100_000, required=False, allow_null=True)
    speed_kmh = serializers.DecimalField(
        max_digits=5, decimal_places=1, min_value=Decimal(0), max_value=Decimal(400), required=False, allow_null=True
    )
    heading_deg = serializers.IntegerField(min_value=0, max_value=359, required=False, allow_null=True)
    recorded_at = serializers.DateTimeField(validators=[_client_time])

    def to_internal_value(self, data):
        # A phone's speed comes with many decimals; keep one.
        if isinstance(data, dict) and isinstance(data.get("speed_kmh"), float):
            data = {**data, "speed_kmh": round(data["speed_kmh"], 1)}
        return super().to_internal_value(data)


class ReferralEmergencySerializer(ValidatedFieldsMixin, LocationInputMixin):
    field_rules = {"callback_phone": "phone"}

    severity = serializers.ChoiceField(choices=SEVERITY_CHOICES, default=SEVERITY_CRITICAL)
    callback_phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")


class ShiftSerializer(serializers.Serializer):
    crew_member = serializers.UUIDField()
    ambulance = serializers.UUIDField(required=False, allow_null=True)
    role = serializers.ChoiceField(choices=CrewMember.ROLE_CHOICES, required=False)
    starts_at = serializers.DateTimeField()
    ends_at = serializers.DateTimeField()
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class ShiftUpdateSerializer(serializers.Serializer):
    ambulance = serializers.UUIDField(required=False, allow_null=True)
    role = serializers.ChoiceField(choices=CrewMember.ROLE_CHOICES, required=False)
    starts_at = serializers.DateTimeField(required=False)
    ends_at = serializers.DateTimeField(required=False)
    note = serializers.CharField(max_length=300, required=False, allow_blank=True)


class TrainingRecordSerializer(serializers.Serializer):
    crew_member = serializers.UUIDField(required=False, allow_null=True)
    user = serializers.UUIDField(required=False, allow_null=True)
    course = serializers.CharField(max_length=150)
    provider = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    certificate_number = serializers.CharField(max_length=60, required=False, allow_blank=True, default="")
    completed_on = serializers.DateField()
    expires_on = serializers.DateField(required=False, allow_null=True)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")

    def validate_course(self, value):
        if not value.strip():
            raise serializers.ValidationError("Name the course.")
        return value

    def validate(self, attrs):
        if bool(attrs.get("crew_member")) == bool(attrs.get("user")):
            raise serializers.ValidationError({"crew_member": "Name exactly one holder: crew_member or user."})
        return attrs


class TrainingRecordUpdateSerializer(serializers.Serializer):
    course = serializers.CharField(max_length=150, required=False)
    provider = serializers.CharField(max_length=150, required=False, allow_blank=True)
    certificate_number = serializers.CharField(max_length=60, required=False, allow_blank=True)
    completed_on = serializers.DateField(required=False)
    expires_on = serializers.DateField(required=False, allow_null=True)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True)
