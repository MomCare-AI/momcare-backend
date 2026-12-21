"""Emergency transport rules (Phase 10B, D15/D18/D19/D22).

Lifecycle (the frontend contract, ``docs/ngo-portal-design.md``)::

    requested --accept (first NGO wins)--> accepted --dispatch (ambulance)--> dispatched
    dispatched --> en_route --> arrived --> handed_to_hospital --close--> closed
    arrived --close (outcome note: treated at the scene, she declined transport)--> closed
    any open status --cancel--> cancelled

**Triggers.** Her SOS (allowed before any enrolment, D18; pressing it is her
consent to share her location *for that case*, D22 builder's call; with a
hospital pregnancy it also raises an SOS-source alert there, D19, which never
touches the risk level) and a hospital's "Request Ambulance for Patient". A
top-tier alert only *suggests* a request (``ambulance_suggested``); nothing here
dispatches on its own.

**Routing (D15).** Every verified NGO whose service area covers her district
gets an offer; the first to accept owns the case (a conditional UPDATE on the
case row, so two simultaneous accepts cannot both win); the others' view closes
because the case policy shows a non-owner NGO only *requested* cases. If nobody
accepts within ``MOMCARE_EMERGENCY_ACCEPT_MINUTES`` (or no NGO covers her
area at all), her hospital is told to arrange transport.

**Access grant.** Accepting creates the owner's ``EmergencyAccessGrant``;
closing or cancelling revokes it (and ``expires_at`` caps it). Her location and
callback number live in ``EmergencyContact``, which RLS shows an NGO only
through an active grant; the payload builders check the same grant in Python.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.geo.typed_areas import areas_named
from momcare_platform.core.notifications import recipients as notification_recipients
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.consents import current_state, current_text_version, has_consent, record_consent
from momcare_platform.core.patients.models import (
    CONSENT_EMERGENCY_LOCATION,
    CONSENT_GRANTED,
    CONSENT_VIA_STAFF,
    Patient,
)
from momcare_platform.modules.pregnancy.emergencies.models import (
    SEVERITY_CRITICAL,
    Ambulance,
    EmergencyAccessGrant,
    EmergencyCase,
    EmergencyContact,
    EmergencyEvent,
    EmergencyOffer,
)

S = EmergencyCase  # short alias for the status constants
logger = logging.getLogger(__name__)

# The NGO's own transitions after it accepted. Strictly in order: the
# frontend's lifecycle, and each step is a timestamp in the response times.
NGO_TRANSITIONS: dict[str, tuple[str, str]] = {
    # action: (from, to)
    "dispatch": (S.STATUS_ACCEPTED, S.STATUS_DISPATCHED),
    "en_route": (S.STATUS_DISPATCHED, S.STATUS_EN_ROUTE),
    "arrive": (S.STATUS_EN_ROUTE, S.STATUS_ARRIVED),
    "hand_over": (S.STATUS_ARRIVED, S.STATUS_HANDED_TO_HOSPITAL),
}
_STAMP = {
    S.STATUS_DISPATCHED: "dispatched_at",
    S.STATUS_EN_ROUTE: "en_route_at",
    S.STATUS_ARRIVED: "arrived_at",
    S.STATUS_HANDED_TO_HOSPITAL: "handed_over_at",
}
_EVENT_FOR = {
    S.STATUS_DISPATCHED: EmergencyEvent.TYPE_DISPATCHED,
    S.STATUS_EN_ROUTE: EmergencyEvent.TYPE_EN_ROUTE,
    S.STATUS_ARRIVED: EmergencyEvent.TYPE_ARRIVED,
    S.STATUS_HANDED_TO_HOSPITAL: EmergencyEvent.TYPE_HANDED_TO_HOSPITAL,
}
MAX_ETA_MINUTES = 6 * 60


class EmergencyError(Exception):
    def __init__(self, message: str, code: str = "invalid", status: int = 400, field: str | None = None, **extra):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field
        self.extra = extra


# ── Small helpers ───────────────────────────────────────────────────────────


def _event(case: EmergencyCase, event_type: str, *, side: str, actor=None, ngo_id=None, note: str = "", **status):
    return EmergencyEvent.objects.create(
        case=case,
        event_type=event_type,
        side=side,
        actor=actor,
        ngo_id=ngo_id,
        note=(note or "")[:500],
        from_status=status.get("from_status", ""),
        to_status=status.get("to_status", ""),
    )


def accept_window() -> timedelta:
    return timedelta(minutes=settings.MOMCARE_EMERGENCY_ACCEPT_MINUTES)


def ngo_name(ngo_id) -> str:
    """An NGO's name by id. Read under the bypass: a hospital or her app cannot
    see NGO rows, and only the name leaves."""
    if ngo_id is None:
        return ""
    from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

    with bypass_rls():
        return Ngo.objects.filter(pk=ngo_id).values_list("name", flat=True).first() or ""


def hospital_name(organization_id) -> str:
    if organization_id is None:
        return ""
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    with bypass_rls():
        return Organization.objects.filter(pk=organization_id).values_list("name", flat=True).first() or ""


def ngo_members(ngo_ids) -> list:
    """Active members of these NGOs (bypass: they are other tenants' accounts
    to whoever raised the case). Only used to address notifications."""
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    with bypass_rls():
        return list(
            User.objects.filter(
                ngo_id__in=list(ngo_ids),
                is_active=True,
                role__code__in=(settings.ROLE_NGO_ADMIN, settings.ROLE_NGO_COORDINATOR),
            )
        )


def _account(user_id) -> list:
    if user_id is None:
        return []
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    with bypass_rls():
        user = User.objects.filter(pk=user_id, is_active=True).first()
    return [user] if user is not None else []


def hospital_people(case: EmergencyCase) -> list:
    """Who at the hospital hears about the case: the care team of her current
    pregnancy (else the admins), the person who requested it, and -- always --
    the hospital admins (transport is the hospital's logistics, D21 ladder)."""
    if case.organization_id is None:
        return []
    people = notification_recipients.hospital_admins(case.organization_id)
    if case.patient_id is not None:
        with bypass_rls():
            patient = Patient.objects.filter(pk=case.patient_id).first()
            pregnancy = patient.current_pregnancy if patient is not None else None
        people += notification_recipients.care_team(pregnancy)
    if case.requested_by_id is not None and case.source == S.SOURCE_CLINICIAN:
        people += _account(case.requested_by_id)
    return people


def _tell(people, text: str, case: EmergencyCase, kind: str = Notification.TYPE_EMERGENCY_UPDATED) -> None:
    notify(
        people,
        notification_type=kind,
        text=text[:255],
        target_kind=Notification.TARGET_EMERGENCY,
        target_id=case.pk,
    )


def _tell_her(case: EmergencyCase, text: str) -> None:
    _tell(_account(case.patient_user_id), text, case)


def _area_label(case: EmergencyCase) -> str:
    parts = [a.name for a in (case.admin2, case.admin1) if a is not None]
    return ", ".join(parts) or "an area with no district recorded"


def ambulance_display_status(ambulance: Ambulance, *, busy_ids: set | None = None) -> str:
    """``busy`` while committed to an open case, else what a person set."""
    if busy_ids is None:
        busy_ids = busy_ambulance_ids(ambulance.ngo_id)
    if ambulance.pk in busy_ids:
        return Ambulance.STATUS_BUSY
    return ambulance.status


def busy_ambulance_ids(ngo_id) -> set:
    return set(
        EmergencyCase.objects.filter(
            owner_ngo_id=ngo_id, ambulance__isnull=False, status__in=EmergencyCase.VEHICLE_STATUSES
        ).values_list("ambulance_id", flat=True)
    )


def _area_from(*candidates):
    """The first (country, admin1, admin2) with an admin1 among the records;
    else the first whose typed province/city name one known area exactly
    (``geo.typed_areas``: the portal's own forms store only the words, so a
    hospital's request reached no NGO before, 17 Dec 2026)."""
    for record in candidates:
        if record is not None and getattr(record, "admin1_id", None):
            return (record.country_code or record.admin1.country_id), record.admin1, record.admin2
    for record in candidates:
        if record is None:
            continue
        code = getattr(record, "country_code", "") or ""
        admin1, admin2 = areas_named(code, getattr(record, "state", ""), getattr(record, "city", ""))
        if admin1 is not None:
            return admin1.country_id, admin1, admin2
    return "", None, None


def ambulance_cover_for(user_id) -> bool | None:
    """Phase 19 (birth plan, design P3): would her SOS reach at least one
    verified NGO's ambulance? The same area and the same ``covering_ngos`` the
    routing above uses. ``None`` when no district is known for her (unknown,
    never "no"); only a yes/no leaves here -- no NGO data. Under the bypass,
    keyed on her own account (she may have no hospital)."""
    from momcare_platform.core.ngo.services import covering_ngos  # noqa: PLC0415
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    with bypass_rls():
        # Her account, read here: a woman before enrolment has no tenant whose
        # session could read it outside the bypass.
        user = User.objects.filter(pk=user_id).first()
        if user is None:
            return None
        patient = Patient.objects.filter(user=user, is_active=True).select_related("location").first()
        _country, admin1, admin2 = _area_from(user, patient, patient.location if patient is not None else None)
        if admin1 is None:
            return None
        return covering_ngos(admin1_id=admin1.pk, admin2_id=admin2.pk if admin2 is not None else None).exists()


# ── Her SOS ─────────────────────────────────────────────────────────────────


def _owner_verified(case: EmergencyCase) -> bool:
    """Review batch 66: a suspended (or otherwise no longer verified) owner NGO
    cannot sign in, so a press folded into its case reached nobody."""
    from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

    if case.owner_ngo_id is None:
        return False
    return Ngo.objects.filter(pk=case.owner_ngo_id, status=Ngo.STATUS_VERIFIED).exists()


def _adopt(case: EmergencyCase, patient: Patient, *, by) -> bool:
    """Review batch 66: a case she opened before any hospital had her
    (``organization`` and ``patient`` empty) joins the hospital that has now
    enrolled her. Left alone, for up to MOMCARE_EMERGENCY_GRANT_MAX_HOURS her
    later presses only moved its pin (no SOS alert, no hospital notice) and her
    hospital's own request was refused ``case_already_open`` for a case it could
    not see or cancel. Runs under the bypass, with the case row locked."""
    if case.organization_id is not None or case.patient_id is not None or patient.user_id != case.patient_user_id:
        return False
    case.patient = patient
    case.organization_id = patient.organization_id
    fields = ["patient", "organization", "updated_at"]
    if case.destination_organization_id is None:
        case.destination_organization_id = patient.organization_id
        case.destination_name = patient.organization.name
        fields += ["destination_organization", "destination_name"]
    pregnancy = patient.current_pregnancy
    if case.source == S.SOURCE_SOS and case.alert_id is None and pregnancy is not None:
        from momcare_platform.modules.pregnancy.alerts.models import Alert  # noqa: PLC0415
        from momcare_platform.modules.pregnancy.alerts.services import raise_source_alert  # noqa: PLC0415

        case.alert = raise_source_alert(
            pregnancy,
            source=Alert.SOURCE_SOS,
            level=Alert.LEVEL_HIGH,
            reason=sos_alert_reason(pregnancy),
            actor=by,
        )
        fields.append("alert")
    case.save(update_fields=fields)
    waiting = case.status == S.STATUS_REQUESTED and (
        case.transport_escalated_at is not None
        or not EmergencyOffer.objects.filter(case=case, declined_at__isnull=True).exists()
    )
    _tell(
        hospital_people(case),
        "She asked for emergency help before she was enrolled and no responder has accepted: please arrange transport."
        if waiting
        else f"She asked for emergency help before she was enrolled; the case is {case.get_status_display().lower()}.",
        case,
        kind=Notification.TYPE_EMERGENCY_REQUESTED if waiting else Notification.TYPE_EMERGENCY_UPDATED,
    )
    return True


def adopt_open_case(patient: Patient, *, by=None) -> bool:
    """Called at enrolment (core via importlib): her open pre-enrolment case, if
    any, joins this hospital."""
    if patient.user_id is None:
        return False
    with bypass_rls():
        case = (
            EmergencyCase.objects.select_for_update()
            .filter(
                patient_user_id=patient.user_id,
                status__in=S.OPEN_STATUSES,
                organization__isnull=True,
                patient__isnull=True,
            )
            .first()
        )
        return case is not None and _adopt(case, patient, by=by)


def _open_case_for_user(user):
    return EmergencyCase.objects.select_for_update().filter(patient_user=user, status__in=S.OPEN_STATUSES).first()


def _update_location(case: EmergencyCase, *, latitude, longitude, accuracy_m, address: str, by) -> bool:
    contact = EmergencyContact.objects.filter(case=case).first()
    if contact is None or latitude is None or longitude is None:
        return False
    contact.latitude, contact.longitude, contact.accuracy_m = latitude, longitude, accuracy_m
    contact.location_updated_at = timezone.now()
    fields = ["latitude", "longitude", "accuracy_m", "location_updated_at", "updated_at"]
    if address:
        contact.address = address
        fields.append("address")
    contact.save(update_fields=fields)
    _event(case, EmergencyEvent.TYPE_LOCATION_UPDATED, side=S.SIDE_MOTHER, actor=by)
    return True


def send_sos(
    user,
    *,
    acknowledged: bool,
    latitude: Decimal | None = None,
    longitude: Decimal | None = None,
    accuracy_m: int | None = None,
    address: str = "",
    callback_phone: str = "",
    country_code: str = "",
    admin1=None,
    admin2=None,
) -> tuple[EmergencyCase, bool]:
    """Her SOS button. Returns ``(case, created)``.

    Allowed before enrolment (D18). ``acknowledged`` is the app's "this shares
    your location with responders" screen: pressing SOS on it is her consent
    to share her location for this one case (D22 builder's call) -- it never
    turns her standing ``emergency_location`` consent on. A second press while
    a case is open returns that case (with her newest location), not a second
    case. Runs under the bypass, keyed on her own account (the pre-enrolment
    self-service pattern): she may have no hospital, and the case may need to
    reach NGOs and a hospital she cannot see.
    """
    if acknowledged is not True:
        raise EmergencyError(
            "Confirm that SOS shares your location with emergency responders.",
            "location_sharing_not_acknowledged",
            field="location_sharing_acknowledged",
        )
    with bypass_rls():
        existing = _open_case_for_user(user)
        if existing is not None and existing.status == S.STATUS_HANDED_TO_HOSPITAL:
            # That emergency is over (she is with the hospital) but nobody closed
            # the case, and nothing closes it on its own. Folding a new press into
            # it reached nobody: no offer, no alert, and the owner NGO's grant had
            # ended. Close it and route this press as the new emergency it is.
            close(existing, side=S.SIDE_SYSTEM, by=None, note="Closed by a new SOS after the handover.")
            existing = None
        elif (
            existing is not None
            and existing.owner_ngo_id is not None
            and (active_grant(existing, existing.owner_ngo_id) is None or not _owner_verified(existing))
        ):
            # Review batch 48: an accepted case whose access has ended (never
            # closed, past MOMCARE_EMERGENCY_GRANT_MAX_HOURS) is over too: the
            # owner can no longer read where she is, so a press folded into it
            # reached nobody. It ends, and this press is routed anew.
            cancel(
                existing,
                side=S.SIDE_SYSTEM,
                by=None,
                reason="Ended by a new SOS after the responder's access had ended.",
                tell_her=False,
            )
            existing = None
        elif (
            existing is not None
            and existing.status == S.STATUS_REQUESTED
            and existing.requested_at < timezone.now() - timedelta(hours=settings.MOMCARE_EMERGENCY_GRANT_MAX_HOURS)
        ):
            # Review batch 58: a request nobody accepted and nobody closed (the
            # hospital handled her alert, the case stayed "requested") swallowed
            # every later press: weeks on, a new emergency reached no hospital, NGO
            # or alert. Past the same limit as a responder's access it is over.
            cancel(
                existing,
                side=S.SIDE_SYSTEM,
                by=None,
                reason="Ended by a new SOS long after the request was made.",
                tell_her=False,
            )
            existing = None
        if existing is not None:
            hers_now = Patient.objects.filter(user=user, is_active=True).select_related("organization").first()
            if hers_now is not None:
                _adopt(existing, hers_now, by=user)
            _update_location(
                existing, latitude=latitude, longitude=longitude, accuracy_m=accuracy_m, address=address, by=user
            )
            return existing, False
        patient = Patient.objects.filter(user=user, is_active=True).select_related("location").first()
        if admin1 is not None:
            area = (country_code or admin1.country_id, admin1, admin2)
        else:
            area = _area_from(user, patient, patient.location if patient is not None else None)
        consent_row = current_state(user)[CONSENT_EMERGENCY_LOCATION]
        standing = consent_row is not None and consent_row.status == CONSENT_GRANTED
        now = timezone.now()
        try:
            with transaction.atomic():
                case = EmergencyCase.objects.create(
                    source=S.SOURCE_SOS,
                    severity=SEVERITY_CRITICAL,
                    country_code=area[0] or "",
                    admin1=area[1],
                    admin2=area[2],
                    patient_user=user,
                    patient=patient,
                    organization_id=patient.organization_id if patient is not None else None,
                    destination_organization_id=patient.organization_id if patient is not None else None,
                    destination_name=patient.organization.name if patient is not None else "",
                    requested_by=user,
                    location_consent_basis=S.CONSENT_STANDING if standing else S.CONSENT_SOS_PRESS,
                    location_consent_at=now,
                    location_consent_text_version=(
                        consent_row.text_version
                        if standing and consent_row is not None
                        else current_text_version(CONSENT_EMERGENCY_LOCATION)
                    ),
                    location_consent_record=consent_row if standing else None,
                    requested_at=now,
                )
        except IntegrityError:
            # Two presses at the same instant: the other one made the case.
            existing = _open_case_for_user(user)
            if existing is None:
                raise
            return existing, False
        EmergencyContact.objects.create(
            case=case,
            latitude=latitude,
            longitude=longitude,
            accuracy_m=accuracy_m,
            location_updated_at=now if latitude is not None else None,
            address=(address or "").strip()[:255],
            callback_phone=(callback_phone or user.phone or (patient.phone if patient is not None else "") or "")[:20],
        )
        _event(case, EmergencyEvent.TYPE_REQUESTED, side=S.SIDE_MOTHER, actor=user, to_status=S.STATUS_REQUESTED)
        # D19: an SOS-source alert at her hospital, never a risk change.
        pregnancy = patient.current_pregnancy if patient is not None else None
        if pregnancy is not None:
            from momcare_platform.modules.pregnancy.alerts.models import Alert  # noqa: PLC0415
            from momcare_platform.modules.pregnancy.alerts.services import raise_source_alert  # noqa: PLC0415

            case.alert = raise_source_alert(
                pregnancy,
                source=Alert.SOURCE_SOS,
                level=Alert.LEVEL_HIGH,
                reason=sos_alert_reason(pregnancy),
                actor=user,
            )
            case.save(update_fields=["alert", "updated_at"])
        offered = _route(case)
        _tell_her(
            case,
            f"Help requested. {offered} responder(s) near you have been asked to come."
            if offered
            else (
                "Help requested. No responder covers your area yet; your hospital has been asked to arrange transport."
                if hospital_people(case)
                else "Help requested. No responder covers your area yet. If you can, call your local emergency "
                "number or go to the nearest hospital."
            ),
        )
    return case, True


SOS_REASON = "She pressed SOS in her app; emergency transport requested"

# Her latest values, in the order a clinician reads them, with their units.
_SOS_VITALS = (
    ("heart_rate", "HR {}"),
    ("spo2", "SpO2 {}%"),
    ("body_temp_f", "Temp {}F"),
    ("respiratory_rate", "RR {}"),
    ("hemoglobin", "Hb {}"),
    ("blood_glucose", "glucose {}"),
)


def _plain_number(value) -> str:
    """118.00 -> 118, 99.10 -> 99.1 (readings are stored as decimals)."""
    text = f"{value}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def sos_alert_reason(pregnancy) -> str:
    """The SOS alert's reason with her latest reading on it (21 Dec 2026: her
    vitals go with her SOS). Read from what is stored -- she never types a
    reading -- and frozen in the alert's own text, so the care team sees the
    values as they stood when she pressed, with when they were taken. Only
    staff read this text: her app, her family's email and the NGO get the plain
    words of ``alerts.notifications.plain_reasons``, never a number."""
    from momcare_platform.modules.pregnancy.vitals.services import latest_readings  # noqa: PLC0415

    reading = latest_readings(pregnancy)
    if reading is None:
        return f"{SOS_REASON}. No reading on record yet."
    parts = []
    if reading.systolic_bp is not None and reading.diastolic_bp is not None:
        parts.append(f"BP {_plain_number(reading.systolic_bp)}/{_plain_number(reading.diastolic_bp)}")
    for name, template in _SOS_VITALS:
        value = getattr(reading, name, None)
        if value is not None:
            parts.append(template.format(_plain_number(value)))
    zone = getattr(pregnancy.patient.location.organization, "timezone", None)
    when = timezone.localtime(reading.recorded_at, zone) if zone else reading.recorded_at
    stamp = f"{when.day} {when:%b %H:%M}"
    values = ", ".join(parts) if parts else "no values"
    return f"{SOS_REASON}. Latest reading {stamp}: {values}"[:255]


# ── A hospital's request ────────────────────────────────────────────────────


@transaction.atomic
def request_for_patient(
    organization,
    patient: Patient,
    *,
    by,
    severity: str,
    alert=None,
    consent_confirmed: bool = False,
    latitude: Decimal | None = None,
    longitude: Decimal | None = None,
    accuracy_m: int | None = None,
    address: str = "",
    callback_phone: str = "",
) -> EmergencyCase:
    """ "Request Ambulance for Patient" (from an alert or her record). A person
    always presses this: a top-tier alert only suggests it. Her location goes
    to the responder only with her emergency-location consent on record, or
    confirmed by staff now (recorded via staff, D22)."""
    hers = Q(patient=patient)
    if patient.user_id is not None:
        # Her account too (review batch 48): an SOS pressed before enrolment
        # (or an NGO field case) carries only her account, and may be another
        # tenant's -- the database's one-open-case-per-account rule then
        # answered a bare 409 and the staff confirmation was lost. Existence
        # is read under the bypass; the case id only if this hospital sees it.
        hers |= Q(patient_user_id=patient.user_id)
    with bypass_rls():
        any_open = EmergencyCase.objects.filter(hers, status__in=S.OPEN_STATUSES).exists()
    if any_open:
        # Scoped in the app too (review batch 66), not only by RLS: the id is
        # named only for a case this hospital owns.
        open_case = EmergencyCase.objects.filter(
            hers, status__in=S.OPEN_STATUSES, organization_id=organization.pk
        ).first()
        raise EmergencyError(
            "She already has an emergency case in progress.",
            "case_already_open",
            status=409,
            case_id=str(open_case.pk) if open_case else None,
        )
    consent_row = current_state(patient)[CONSENT_EMERGENCY_LOCATION]
    if has_consent(patient, CONSENT_EMERGENCY_LOCATION):
        basis = S.CONSENT_STANDING
    elif consent_confirmed is True:
        consent_row, _changed = record_consent(
            purpose=CONSENT_EMERGENCY_LOCATION,
            status=CONSENT_GRANTED,
            recorded_by=by,
            recorded_via=CONSENT_VIA_STAFF,
            patient=patient,
            note="Request Ambulance for Patient",
        )
        basis = S.CONSENT_STAFF_CONFIRMED
    else:
        raise EmergencyError(
            "Confirm she agrees to share her location with the ambulance service (consent_confirmed).",
            "consent_required",
            field="consent_confirmed",
        )
    country, admin1, admin2 = _area_from(patient, patient.location)
    if not address:
        address = ", ".join(p for p in (patient.address_line1, patient.address_line2, patient.city) if p)
    now = timezone.now()
    case = EmergencyCase.objects.create(
        source=S.SOURCE_CLINICIAN,
        severity=severity,
        country_code=country or "",
        admin1=admin1,
        admin2=admin2,
        patient_user_id=patient.user_id,
        patient=patient,
        alert=alert,
        organization=organization,
        destination_organization=organization,
        destination_name=organization.name,
        requested_by=by,
        location_consent_basis=basis,
        location_consent_at=now,
        location_consent_text_version=(consent_row.text_version if consent_row is not None else ""),
        location_consent_record=consent_row,
        requested_at=now,
    )
    EmergencyContact.objects.create(
        case=case,
        latitude=latitude,
        longitude=longitude,
        accuracy_m=accuracy_m,
        location_updated_at=now if latitude is not None else None,
        address=(address or "")[:255],
        callback_phone=(callback_phone or patient.phone or "")[:20],
    )
    _event(case, EmergencyEvent.TYPE_REQUESTED, side=S.SIDE_HOSPITAL, actor=by, to_status=S.STATUS_REQUESTED)
    _route(case)
    _tell_her(case, f"{organization.name} has requested an ambulance for you.")
    return case


# ── An NGO's own emergency, from a community referral (Phase 22, N4) ────────


def open_from_referral(
    referral,
    *,
    ngo_id,
    by,
    severity: str = SEVERITY_CRITICAL,
    latitude: Decimal | None = None,
    longitude: Decimal | None = None,
    accuracy_m: int | None = None,
    address: str = "",
    callback_phone: str = "",
) -> EmergencyCase:
    """A coordinator opens an emergency case from one of its own **emergency**
    community referrals (design N1 / N4): the woman its worker found with an
    emergency sign needs an ambulance now. Owned by that NGO at once
    (``accepted``, its access grant created) -- never routed to other NGOs; the
    first-accept rules for every other case are untouched.

    Her location for the case: the point the coordinator gives (where she is
    now), else her registered home -- only with her NGO-side ``home_location``
    consent. The basis recorded is her acknowledgement with the referral
    (``ngo_recorded``): the case goes to the hospital she agreed to be referred
    to, which can read it and its contact like any case of its own. When she
    linked her app to the NGO's record, her app sees the case too (the NGO is
    never told which account)."""
    from momcare_platform.modules.pregnancy.community import services as community  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.community.models import (  # noqa: PLC0415
        PURPOSE_COMMUNITY_OUTREACH,
        PURPOSE_HOME_LOCATION,
        URGENCY_EMERGENCY,
    )

    if referral.urgency != URGENCY_EMERGENCY:
        raise EmergencyError(
            "Only an emergency referral can open an emergency case.", "not_emergency_referral", status=409
        )
    if not referral.is_open:
        raise EmergencyError("This referral is no longer open.", "referral_not_open", status=409)
    member = referral.member
    if member.is_deidentified or not community.has_consent(member, PURPOSE_COMMUNITY_OUTREACH):
        raise EmergencyError(
            "Her consent to the NGO keeping her details is withdrawn.", "consent_withdrawn", status=409
        )
    if severity not in (SEVERITY_CRITICAL, "urgent"):
        raise EmergencyError("Choose urgent or critical.", "invalid_severity", field="severity")
    if (latitude is None) != (longitude is None):
        raise EmergencyError("Send latitude and longitude together.", field="latitude")
    now = timezone.now()
    with transaction.atomic():
        # Review batch 41: checked again under the lock her withdrawal takes
        # before it de-identifies her (``outreach_consent_held``). Unlocked, a
        # case opened while a withdrawal committed kept the phone and home the
        # sweep had just cleared, on a referral it had just cancelled.
        if not community.outreach_consent_held(member):
            raise EmergencyError(
                "Her consent to the NGO keeping her details is withdrawn.", "consent_withdrawn", status=409
            )
        referral = type(referral).objects.select_for_update().get(pk=referral.pk)
        if not referral.is_open:
            raise EmergencyError("This referral is no longer open.", "referral_not_open", status=409)
        member.refresh_from_db()
        if (
            latitude is None
            and member.home_latitude is not None
            and community.has_consent(member, PURPOSE_HOME_LOCATION)
        ):
            latitude, longitude, accuracy_m = member.home_latitude, member.home_longitude, None
        if EmergencyCase.objects.filter(community_referral=referral, status__in=S.OPEN_STATUSES).exists():
            raise EmergencyError(
                "An emergency case from this referral is already in progress.", "case_already_open", status=409
            )
        try:
            with transaction.atomic():
                case = EmergencyCase.objects.create(
                    source=S.SOURCE_NGO_FIELD,
                    status=S.STATUS_ACCEPTED,
                    severity=severity,
                    country_code=member.country_code or "",
                    admin1=member.admin1,
                    admin2=member.admin2,
                    patient_user_id=member.user_id,
                    organization_id=referral.to_organization_id,
                    destination_organization_id=referral.to_organization_id,
                    destination_name=referral.hospital_name,
                    requested_by=by,
                    location_consent_basis=S.CONSENT_NGO_RECORDED,
                    location_consent_at=referral.consent_acknowledged_at,
                    location_consent_text_version=referral.consent_text_version,
                    owner_ngo_id=ngo_id,
                    requested_at=now,
                    accepted_at=now,
                    community_referral=referral,
                )
        except IntegrityError:
            raise EmergencyError(
                "She already has an emergency case in progress.", "case_already_open", status=409
            ) from None
        # The grant first: the contact row's policy admits this NGO only
        # through it (the insert is checked against the same policy).
        EmergencyAccessGrant.objects.create(
            case=case,
            ngo_id=ngo_id,
            granted_at=now,
            expires_at=now + timedelta(hours=settings.MOMCARE_EMERGENCY_GRANT_MAX_HOURS),
        )
        EmergencyContact.objects.create(
            case=case,
            latitude=latitude,
            longitude=longitude,
            accuracy_m=accuracy_m,
            location_updated_at=now if latitude is not None else None,
            address=(address or "").strip()[:255],
            callback_phone=(callback_phone or member.phone or "")[:20],
        )
        name = ngo_name(ngo_id)
        _event(
            case,
            EmergencyEvent.TYPE_REQUESTED,
            side=S.SIDE_NGO,
            actor=by,
            ngo_id=ngo_id,
            to_status=S.STATUS_REQUESTED,
            note=f"Opened by {name} from an emergency community referral.",
        )
        _event(
            case,
            EmergencyEvent.TYPE_ACCEPTED,
            side=S.SIDE_NGO,
            actor=by,
            ngo_id=ngo_id,
            from_status=S.STATUS_REQUESTED,
            to_status=S.STATUS_ACCEPTED,
        )
    _tell(
        hospital_people(case),
        f"{name} opened an emergency transport case for a woman it referred to you, and will bring her in.",
        case,
        Notification.TYPE_EMERGENCY_REQUESTED,
    )
    _tell_her(case, f"{name} is arranging an ambulance for you.")
    return case


# ── Routing (D15) ───────────────────────────────────────────────────────────


def _route(case: EmergencyCase) -> int:
    """Offer the case to every verified NGO covering her district. Under the
    bypass: the NGO list and the offer rows belong to no session that raised
    the case. With nobody to offer it to, the hospital hears at once."""
    from momcare_platform.core.ngo.services import covering_ngos  # noqa: PLC0415

    with bypass_rls():
        ngos = (
            list(covering_ngos(admin1_id=case.admin1_id, admin2_id=case.admin2_id))
            if case.admin1_id is not None
            else []
        )
        for ngo in ngos:
            EmergencyOffer.objects.create(case=case, ngo=ngo, offered_at=case.requested_at)
        _event(
            case,
            EmergencyEvent.TYPE_ROUTED,
            side=S.SIDE_SYSTEM,
            note=f"Sent to {len(ngos)} NGO(s) covering {_area_label(case)}.",
        )
    if ngos:
        severity = case.get_severity_display().lower()
        _tell(
            ngo_members(n.pk for n in ngos),
            f"Emergency transport needed in {_area_label(case)} ({severity}). Accept it in Emergencies.",
            case,
            Notification.TYPE_EMERGENCY_REQUESTED,
        )
    else:
        with bypass_rls():
            # Her message is the caller's (review batch 48): she was told
            # "No responder has accepted yet" AND the caller's own words.
            _escalate(case, reason="No verified NGO covers her area.", tell_her=False)
    return len(ngos)


def offer_for(case_id, ngo_id) -> EmergencyOffer | None:
    return EmergencyOffer.objects.filter(case_id=case_id, ngo_id=ngo_id).first()


def accept(case: EmergencyCase, *, ngo_id, by) -> EmergencyCase:
    """First to accept owns it. The ownership write is one conditional UPDATE
    (``WHERE status = 'requested'``): Postgres re-checks the condition on the
    row after a concurrent writer commits, so of two simultaneous accepts
    exactly one changes a row and the other finds the case already taken."""
    offer = offer_for(case.pk, ngo_id)
    if offer is None or offer.declined_at is not None:
        raise EmergencyError("This request was not sent to your NGO.", "not_offered", status=404)
    now = timezone.now()
    with transaction.atomic():
        # Review batch 58: the declined check above ran unlocked, so a colleague's
        # Decline committing in between (the case already escalated to the hospital
        # as "every NGO declined") still let this NGO take the case and a grant to
        # her location. Lock the case (decline's own first lock) and read the offer
        # again: a new statement sees the committed decline.
        EmergencyCase.objects.select_for_update().filter(pk=case.pk).first()
        if not EmergencyOffer.objects.filter(case_id=case.pk, ngo_id=ngo_id, declined_at__isnull=True).exists():
            raise EmergencyError("This request was not sent to your NGO.", "not_offered", status=404)
        won = EmergencyCase.objects.filter(pk=case.pk, status=S.STATUS_REQUESTED).update(
            status=S.STATUS_ACCEPTED, owner_ngo_id=ngo_id, accepted_at=now, updated_at=now
        )
        if not won:
            current = EmergencyCase.objects.filter(pk=case.pk).values_list("status", "owner_ngo_id").first()
            if current is not None and current[1] == ngo_id:
                raise EmergencyError("Your NGO already accepted this case.", "already_yours", status=409)
            if current is not None and current[0] == S.STATUS_CANCELLED:
                raise EmergencyError("This request was cancelled.", "cancelled", status=409)
            raise EmergencyError("Another responder has already accepted this case.", "already_accepted", status=409)
        case.refresh_from_db()
        EmergencyAccessGrant.objects.create(
            case=case,
            ngo_id=ngo_id,
            granted_at=now,
            expires_at=now + timedelta(hours=settings.MOMCARE_EMERGENCY_GRANT_MAX_HOURS),
        )
        _event(
            case,
            EmergencyEvent.TYPE_ACCEPTED,
            side=S.SIDE_NGO,
            actor=by,
            ngo_id=ngo_id,
            from_status=S.STATUS_REQUESTED,
            to_status=S.STATUS_ACCEPTED,
        )
    name = ngo_name(ngo_id)
    _tell_her(case, f"{name} is responding to your emergency and will contact you.")
    _tell(hospital_people(case), f"{name} accepted the emergency transport request.", case)
    return case


@transaction.atomic
def decline(case: EmergencyCase, *, ngo_id, by, reason: str = "") -> EmergencyOffer:
    """An NGO cannot take it (no vehicle free, too far). Its view closes; when
    every offer is declined the hospital hears at once rather than waiting."""
    # Lock the case first (accept's own order) and re-read it: a decline racing
    # another NGO's accept read "requested" from its stale copy and could hand
    # an accepted case to the hospital as unaccepted. Once accepted by another
    # NGO the row is no longer visible to this one: the same refusal.
    locked = EmergencyCase.objects.select_for_update().filter(pk=case.pk).first()
    offer = EmergencyOffer.objects.select_for_update().filter(case=case, ngo_id=ngo_id).first()
    if locked is None or offer is None or locked.status != S.STATUS_REQUESTED:
        raise EmergencyError("Only a waiting request can be declined.", "not_declinable")
    if offer.declined_at is not None:
        raise EmergencyError("Your NGO already declined this request.", "already_declined", status=409)
    _event(case, EmergencyEvent.TYPE_DECLINED, side=S.SIDE_NGO, actor=by, ngo_id=ngo_id, note=reason)
    offer.declined_at = timezone.now()
    offer.declined_by = by
    offer.decline_reason = (reason or "").strip()[:500]
    offer.save(update_fields=["declined_at", "declined_by", "decline_reason"])
    with bypass_rls():
        all_declined = not EmergencyOffer.objects.filter(case=case, declined_at__isnull=True).exists()
        if all_declined and locked.transport_escalated_at is None:
            _escalate(EmergencyCase.objects.get(pk=case.pk), reason="Every NGO covering her area declined.")
    return offer


# ── The owner's steps ───────────────────────────────────────────────────────


def _locked(case: EmergencyCase) -> EmergencyCase:
    return EmergencyCase.objects.select_for_update().get(pk=case.pk)


def _require_owner(case: EmergencyCase, ngo_id) -> None:
    if case.owner_ngo_id != ngo_id:
        raise EmergencyError("Accept the case before updating it.", "not_owner", status=403)


def _require_access(case: EmergencyCase, ngo_id) -> None:
    """The owner AND its access still live (review batch 66): once the grant has
    ended the owner can no longer read where she is, and her next press ends the
    case -- it must not dispatch on it or choose which hospital reads her
    location. Closing and cancelling keep the plain owner check."""
    _require_owner(case, ngo_id)
    if active_grant(case, ngo_id) is None:
        raise EmergencyError("Your access to this case has ended.", "access_ended", status=409)


def _eta(eta_minutes) -> datetime | None:
    if eta_minutes is None:
        return None
    if not 0 <= int(eta_minutes) <= MAX_ETA_MINUTES:
        raise EmergencyError(f"ETA must be 0 to {MAX_ETA_MINUTES} minutes.", field="eta_minutes")
    return timezone.now() + timedelta(minutes=int(eta_minutes))


@transaction.atomic
def advance(case: EmergencyCase, *, action: str, ngo_id, by, ambulance_id=None, eta_minutes=None, note: str = ""):
    """dispatch (an available ambulance of this NGO) / en_route / arrive / hand_over."""
    case = _locked(case)
    _require_access(case, ngo_id)
    from_status, to_status = NGO_TRANSITIONS[action]
    if case.status != from_status:
        raise EmergencyError(
            f"The case is {case.get_status_display().lower()}; it cannot be marked "
            f"{dict(S.STATUS_CHOICES)[to_status].lower()} now.",
            "invalid_transition",
        )
    fields = ["status", _STAMP[to_status], "updated_at"]
    if action == "dispatch":
        if not ambulance_id:
            raise EmergencyError("Choose the ambulance you are sending.", "ambulance_required", field="ambulance")
        ambulance = (
            Ambulance.objects.select_for_update().filter(pk=ambulance_id, ngo_id=ngo_id, is_active=True).first()
        )
        if ambulance is None:
            raise EmergencyError("Ambulance not found.", "ambulance_not_found", status=404, field="ambulance")
        if ambulance.status == Ambulance.STATUS_OFF:
            raise EmergencyError("This ambulance is off duty.", "ambulance_off", field="ambulance")
        if ambulance.pk in busy_ambulance_ids(ngo_id):
            raise EmergencyError("This ambulance is already on another case.", "ambulance_busy", field="ambulance")
        case.ambulance = ambulance
        fields.append("ambulance")
    eta = _eta(eta_minutes)
    if eta is not None:
        case.eta_at = eta
        # A person's estimate (review batch 48): it kept the provider's label.
        case.eta_provider = ""
        fields += ["eta_at", "eta_provider"]
    case.status = to_status
    setattr(case, _STAMP[to_status], timezone.now())
    case.save(update_fields=fields)
    _event(
        case,
        _EVENT_FOR[to_status],
        side=S.SIDE_NGO,
        actor=by,
        ngo_id=ngo_id,
        note=note,
        from_status=from_status,
        to_status=to_status,
    )
    if to_status == S.STATUS_DISPATCHED:
        when = f" Expected in about {int(eta_minutes)} minutes." if eta is not None else ""
        _tell_her(case, f"An ambulance is on its way.{when}")
        _tell(hospital_people(case), "The ambulance has been dispatched.", case)
    elif to_status == S.STATUS_ARRIVED:
        _tell_her(case, "The ambulance has arrived.")
    elif to_status == S.STATUS_HANDED_TO_HOSPITAL:
        destination = case.destination_name or "the hospital"
        _tell(hospital_people(case), f"She has been handed over at {destination}.", case)
    return case


@transaction.atomic
def update_eta(case: EmergencyCase, *, ngo_id, by, eta_minutes) -> EmergencyCase:
    case = _locked(case)
    _require_access(case, ngo_id)
    if case.status not in (S.STATUS_ACCEPTED, S.STATUS_DISPATCHED, S.STATUS_EN_ROUTE):
        raise EmergencyError("The arrival time can change only before the ambulance arrives.", "invalid_transition")
    case.eta_at = _eta(eta_minutes)
    case.eta_provider = ""  # set by a person (review batch 48)
    case.save(update_fields=["eta_at", "eta_provider", "updated_at"])
    _event(case, EmergencyEvent.TYPE_ETA_UPDATED, side=S.SIDE_NGO, actor=by, ngo_id=ngo_id, note=f"{eta_minutes} min")
    return case


@transaction.atomic
def set_destination(case: EmergencyCase, *, ngo_id, by, organization_id) -> EmergencyCase:
    """Where she is being taken (an approved hospital). For an SOS from a woman
    with no hospital, the receiving hospital also becomes the case's hospital,
    so it can read the case and the coordination notes."""
    case = _locked(case)
    _require_access(case, ngo_id)
    if not case.is_open or case.status == S.STATUS_HANDED_TO_HOSPITAL:
        raise EmergencyError("The destination can change only before the handover.", "invalid_transition")
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    with bypass_rls():
        hospital = (
            Organization.objects.filter(pk=organization_id, status=Organization.STATUS_APPROVED, is_active=True)
            .only("id", "name")
            .first()
        )
    if hospital is None:
        raise EmergencyError("Hospital not found.", "hospital_not_found", status=404, field="organization")
    previous_destination = case.destination_organization_id
    case.destination_organization_id = hospital.pk
    case.destination_name = hospital.name
    fields = ["destination_organization", "destination_name", "updated_at"]
    # Her SOS before enrolment: the hospital she is taken to is the case's
    # hospital. A corrected destination moves that too -- before, the first
    # (wrong) hospital kept the case and her location and callback for good,
    # while the right one was told she was coming and got a 404.
    newly_responsible = case.organization_id is None or (
        case.source == S.SOURCE_SOS
        and case.patient_id is None
        and case.organization_id == previous_destination
        and previous_destination != hospital.pk
    )
    if newly_responsible:
        case.organization_id = hospital.pk
        fields.append("organization")
    case.save(update_fields=fields)
    _event(case, EmergencyEvent.TYPE_DESTINATION_SET, side=S.SIDE_NGO, actor=by, ngo_id=ngo_id, note=hospital.name)
    _tell(
        notification_recipients.hospital_admins(hospital.pk),
        f"{ngo_name(ngo_id)} is bringing a woman in an emergency to your hospital.",
        case,
    )
    return case


def _revoke(case: EmergencyCase, reason: str) -> int:
    now = timezone.now()
    revoked = EmergencyAccessGrant.objects.filter(case=case, revoked_at__isnull=True).update(
        revoked_at=now, revoke_reason=reason
    )
    if revoked:
        _event(case, EmergencyEvent.TYPE_ACCESS_REVOKED, side=S.SIDE_SYSTEM, note=f"Case {reason}")
    return revoked


def release_suspended_ngo(ngo_id) -> int:
    """Review batch 66: the NGO was suspended. Its access to every open case it
    owns ends now, the hospital is asked to arrange transport, and she is told
    to press SOS again if she still needs help (that press is routed anew: see
    ``_owner_verified``). Called from ``core/ngo/review.py`` inside the decision's
    transaction. Returns the number of cases released."""
    released = 0
    with bypass_rls():
        cases = list(
            EmergencyCase.objects.select_for_update()
            .filter(owner_ngo_id=ngo_id, status__in=S.OPEN_STATUSES)
            .order_by("pk")
        )
        for case in cases:
            _revoke(case, "ended: the responder was suspended")
            if case.status == S.STATUS_HANDED_TO_HOSPITAL:
                continue  # she is with the hospital already: only the access ends
            _tell(
                hospital_people(case),
                "The responder handling her emergency can no longer act on it: please arrange transport.",
                case,
                kind=Notification.TYPE_EMERGENCY_UNACCEPTED,
            )
            _tell_her(
                case,
                "The responder handling your request can no longer help. If you still need help, press SOS again.",
            )
            released += 1
    return released


@transaction.atomic
def close(case: EmergencyCase, *, side: str, by, ngo_id=None, note: str = "") -> EmergencyCase:
    """The owner closes after the handover (or after arriving, with an outcome
    note: treated at the scene, she declined transport); the hospital may
    close once she is handed over. The access grant ends here."""
    case = _locked(case)
    cleaned = (note or "").strip()
    if side == S.SIDE_NGO:
        _require_owner(case, ngo_id)
        if case.status == S.STATUS_ARRIVED and not cleaned:
            raise EmergencyError(
                "Say what happened (e.g. treated at the scene) when closing before a handover.",
                "note_required",
                field="note",
            )
        allowed: tuple[str, ...] = (S.STATUS_ARRIVED, S.STATUS_HANDED_TO_HOSPITAL)
    else:
        allowed = (S.STATUS_HANDED_TO_HOSPITAL,)
    if case.status not in allowed:
        raise EmergencyError("This case cannot be closed yet.", "invalid_transition")
    previous = case.status
    case.status = S.STATUS_CLOSED
    case.closed_at = timezone.now()
    case.outcome_note = cleaned[:500]
    case.save(update_fields=["status", "closed_at", "outcome_note", "updated_at"])
    _event(
        case,
        EmergencyEvent.TYPE_CLOSED,
        side=side,
        actor=by,
        ngo_id=ngo_id,
        note=cleaned,
        from_status=previous,
        to_status=S.STATUS_CLOSED,
    )
    _revoke(case, "closed")
    return case


@transaction.atomic
def cancel(
    case: EmergencyCase, *, side: str, by, ngo_id=None, reason: str = "", tell_her: bool = True
) -> EmergencyCase:
    """She (her SOS), the hospital (its case) or the owning NGO stops the
    case. A hospital or NGO must say why; she need not. Access ends."""
    case = _locked(case)
    if not case.is_open:
        raise EmergencyError("This case is already finished.", "already_finished", status=409)
    cleaned = (reason or "").strip()
    if side == S.SIDE_NGO:
        _require_owner(case, ngo_id)
    if side in (S.SIDE_NGO, S.SIDE_HOSPITAL) and not cleaned:
        raise EmergencyError("Give a reason for cancelling.", "reason_required", field="reason")
    previous = case.status
    case.status = S.STATUS_CANCELLED
    case.cancelled_at = timezone.now()
    case.cancelled_by_side = side
    case.cancel_reason = cleaned[:500]
    case.save(update_fields=["status", "cancelled_at", "cancelled_by_side", "cancel_reason", "updated_at"])
    _event(
        case,
        EmergencyEvent.TYPE_CANCELLED,
        side=side,
        actor=by,
        ngo_id=ngo_id,
        note=cleaned,
        from_status=previous,
        to_status=S.STATUS_CANCELLED,
    )
    _revoke(case, "cancelled")
    owner_members = ngo_members([case.owner_ngo_id]) if case.owner_ngo_id else []
    if side != S.SIDE_MOTHER and tell_her:
        _tell_her(case, "Your emergency request was cancelled." + (f" {cleaned}" if cleaned else ""))
    if side != S.SIDE_HOSPITAL:
        _tell(hospital_people(case), "The emergency transport case was cancelled.", case)
    if side != S.SIDE_NGO:
        _tell(owner_members, "An emergency case you accepted was cancelled.", case)
    return case


# ── No acceptance in time (D15) ─────────────────────────────────────────────


def _escalate(case: EmergencyCase, *, reason: str, tell_her: bool = True) -> bool:
    """Tell her hospital to arrange transport (and her, if she has none).
    Caller holds the bypass. The case stays open: an NGO may still accept."""
    now = timezone.now()
    changed = EmergencyCase.objects.filter(
        pk=case.pk, status=S.STATUS_REQUESTED, transport_escalated_at__isnull=True
    ).update(transport_escalated_at=now, updated_at=now)
    if not changed:
        # Accepted, cancelled or already escalated since it was read (the sweep
        # and a last decline can race): nobody is told "no NGO accepted" twice,
        # or after one did.
        return False
    case.transport_escalated_at = now
    _event(case, EmergencyEvent.TYPE_ESCALATED, side=S.SIDE_SYSTEM, note=reason)
    hospital = hospital_people(case)
    if hospital:
        who = ""
        if case.patient_id is not None:
            patient = Patient.objects.filter(pk=case.patient_id).first()
            who = f" for {patient.full_name}" if patient is not None else ""
        _tell(
            hospital,
            f"No NGO has accepted the emergency transport request{who}. Please arrange transport. {reason}",
            case,
            Notification.TYPE_EMERGENCY_UNACCEPTED,
        )
        if tell_her:
            _tell_her(case, "No responder has accepted yet. Your hospital has been asked to arrange transport.")
    elif tell_her:
        _tell_her(
            case,
            "No responder has accepted yet. If you can, call your local emergency number or go to the nearest hospital.",
        )
    return True


def escalate_unaccepted(*, now: datetime | None = None) -> int:
    """Every requested case past the acceptance window, once. Caller holds the
    bypass (every NGO and hospital, like ``escalate_alerts``). Idempotent."""
    now = now or timezone.now()
    due = EmergencyCase.objects.filter(
        status=S.STATUS_REQUESTED,
        transport_escalated_at__isnull=True,
        requested_at__lte=now - accept_window(),
    ).select_related("admin1", "admin2")
    count = 0
    for case in due:
        minutes = settings.MOMCARE_EMERGENCY_ACCEPT_MINUTES
        try:
            # Its own savepoint: one case's failure must not roll back the
            # hand-off of every other case in this run.
            with transaction.atomic():
                escalated = _escalate(case, reason=f"Nobody accepted within {minutes} minutes.")
        except Exception:
            logger.exception("Escalating emergency case %s failed; the sweep goes on", case.pk)
            continue
        if escalated:
            count += 1
    return count


# ── Suggestion from an alert ────────────────────────────────────────────────


def open_case_exists():
    """``Exists`` for an Alert queryset: her patient has an open case."""
    from django.db.models import Exists, OuterRef  # noqa: PLC0415

    return Exists(
        EmergencyCase.objects.filter(patient__pregnancies=OuterRef("pregnancy_id"), status__in=S.OPEN_STATUSES)
    )


def ambulance_suggested(alert) -> bool:
    """A top-tier, live High alert *suggests* requesting an ambulance (the
    frontend shows a prompt; a person decides). Never for a patient whose case
    is already open. Uses the list's ``has_open_emergency`` annotation when
    present (one subquery for the page, not a query per row)."""
    from momcare_platform.modules.pregnancy.alerts import escalation  # noqa: PLC0415

    if not (alert.is_live and alert.level == alert.LEVEL_HIGH and alert.tier >= escalation.MAX_TIER):
        return False
    annotated = getattr(alert, "has_open_emergency", None)
    if annotated is not None:
        return not annotated
    return not EmergencyCase.objects.filter(
        patient__pregnancies=alert.pregnancy_id, status__in=S.OPEN_STATUSES
    ).exists()


# ── Access ──────────────────────────────────────────────────────────────────


def active_grant(case: EmergencyCase, ngo_id) -> EmergencyAccessGrant | None:
    """The application-level twin of the contact table's RLS policy."""
    return (
        EmergencyAccessGrant.objects.filter(
            case=case, ngo_id=ngo_id, revoked_at__isnull=True, expires_at__gt=timezone.now()
        )
        .order_by("-granted_at")
        .first()
    )
