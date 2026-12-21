"""Live ambulance positions and the ETA (Phase 22, design N4).

**Positions.** The crew's app (a field worker linked to a ``CrewMember`` of
the ambulance) or a coordinator relaying a fix posts batches of GPS fixes.
They are accepted **only while the ambulance is committed to a case** --
dispatched, en route or arrived -- the case is found by the server (the app
never names it), and only while the owning NGO's access grant on that case is
live (the moment her location stops being shared, so do the fixes). Each fix
is idempotent on (ambulance, ``recorded_at``): a replayed batch stores nothing
twice (design X7).

**ETA** (``eta_for``), derived on read (X9) from the newest fix:

- dispatched / en route: to her (the case's contact point -- read by each
  caller through their own access: the NGO through its grant, the hospital as
  the case's hospital, her own app under the bypass keyed on her account);
- arrived (she is being taken in): to the destination hospital's branch
  (``Location.latitude/longitude``, Phase 22); without coordinates the answer
  says ``destination_not_located``.

Every ETA names its ``provider`` and says ``estimate`` (``routing.py``). The
newest fix of a batch also refreshes ``EmergencyCase.eta_at`` while she is
being reached, with ``eta_provider`` saying it was computed. Nobody but the
owning NGO's track view ever sees the history of fixes; the hospital sees the
latest fix. Her app (21 Dec 2026) sees the ETA and, only while the ambulance
is coming to her (dispatched / en route) and the owning NGO's grant is live,
the latest fix (``her_ambulance_position``) -- so her map can show it moving
towards her, as a ride app does. Never the track, never after it reaches her.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError
from django.db.models import F, OuterRef, Q, Subquery
from django.utils import timezone

from momcare_platform.core.common import retention, sync
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.emergencies import routing
from momcare_platform.modules.pregnancy.emergencies.models import (
    Ambulance,
    AmbulancePosition,
    CrewMember,
    EmergencyCase,
    EmergencyContact,
)
from momcare_platform.modules.pregnancy.emergencies.services import EmergencyError, active_grant

S = EmergencyCase
LEG_TO_HER = "to_her"
LEG_TO_HOSPITAL = "to_hospital"
MAX_TRACK_POINTS = 500
ETA_CACHE_SECONDS = 120


# ── Which case a vehicle is on ──────────────────────────────────────────────


def committed_case(ambulance: Ambulance) -> EmergencyCase | None:
    """The open case this NGO's ambulance is committed to (at most one: a
    busy ambulance cannot be dispatched again)."""
    return (
        EmergencyCase.objects.filter(ambulance=ambulance, owner_ngo_id=ambulance.ngo_id, status__in=S.VEHICLE_STATUSES)
        .order_by("-dispatched_at")
        .first()
    )


def crew_record(user) -> CrewMember | None:
    """The active crew member this account is (Phase 22: ``CrewMember.user``),
    in the caller's NGO session."""
    return CrewMember.objects.filter(user=user, is_active=True, ngo_id=user.ngo_id).select_related("ambulance").first()


# ── Posting fixes ───────────────────────────────────────────────────────────


def live_case_for(ambulance: Ambulance) -> EmergencyCase:
    """The case a fix belongs to, or a refusal for the whole batch: no case in
    progress (409 ``no_live_case``), or the NGO's access to it has ended (409
    ``access_ended``: its location is no longer shared, so neither are fixes)."""
    case = committed_case(ambulance)
    if case is None:
        raise EmergencyError(
            "This ambulance is not on a case in progress (dispatched, en route or arrived): positions are "
            "accepted only then.",
            "no_live_case",
            status=409,
        )
    if active_grant(case, ambulance.ngo_id) is None:
        raise EmergencyError(
            "Your access to this case has ended, so its positions are no longer recorded.",
            "access_ended",
            status=409,
        )
    return case


def record_fix(case: EmergencyCase, ambulance: Ambulance, data: dict, *, by, source: str) -> sync.ItemResult:
    """One validated fix (``PositionSerializer``'s data) into the ledger."""
    from rest_framework.exceptions import ValidationError  # noqa: PLC0415

    client_id = str(data["client_id"])
    recorded_at: datetime = data["recorded_at"]
    if case.dispatched_at is not None and recorded_at < case.dispatched_at - timedelta(minutes=1):
        raise ValidationError(
            {"recorded_at": ["Recorded before the ambulance was dispatched on this case."], "code": "before_dispatch"}
        )
    try:
        row, created = sync.find_or_create(
            AmbulancePosition,
            lookup={"ambulance": ambulance, "recorded_at": recorded_at},
            create=lambda: AmbulancePosition.objects.create(
                ngo_id=ambulance.ngo_id,
                ambulance=ambulance,
                case=case,
                latitude=data["latitude"],
                longitude=data["longitude"],
                accuracy_m=data.get("accuracy_m"),
                speed_kmh=data.get("speed_kmh"),
                heading_deg=data.get("heading_deg"),
                recorded_at=recorded_at,
                recorded_by=by,
                source=source,
            ),
        )
    except IntegrityError:
        # The ambulance already has a fix at this moment on an earlier case
        # that this NGO can no longer see (its grant ended): the winner lookup
        # finds nothing and the whole batch answered 500, retried forever.
        row, created = None, False
    if row is None or row.case_id != case.pk:
        raise ValidationError(
            {"recorded_at": ["This ambulance already has a fix at this moment on another case."], "code": "time_taken"}
        )
    return sync.ItemResult(client_id, sync.CREATED if created else sync.DUPLICATE, id=str(row.pk))


def refresh_case_eta(case: EmergencyCase) -> None:
    """While she is being reached, the newest fix sets the case's ``eta_at``
    (no event per fix: the log keeps a person's ETA changes). Runs in the NGO
    session that posted the fixes, which can read her contact point through
    its grant."""
    if case.status not in (S.STATUS_DISPATCHED, S.STATUS_EN_ROUTE):
        return
    position = latest_position(case)
    contact = EmergencyContact.objects.filter(case=case).first()
    eta = eta_for(case, position=position, pickup=contact)
    if eta is None or eta["eta_at"] is None:
        return
    EmergencyCase.objects.filter(pk=case.pk).update(
        eta_at=eta["eta_at"], eta_provider=eta["provider"], updated_at=timezone.now()
    )


# ── Reading ─────────────────────────────────────────────────────────────────


def latest_position(case: EmergencyCase) -> AmbulancePosition | None:
    """The newest fix the caller may read (each caller's own RLS applies;
    her app calls this under the bypass, keyed on her own case)."""
    return AmbulancePosition.objects.filter(case=case).order_by("-recorded_at").first()


def her_ambulance_position(case: EmergencyCase, *, now: datetime | None = None) -> dict | None:
    """The latest fix of the ambulance coming to her, for her own app, or
    None. Only while the case is dispatched or en route (on its way to her:
    once it has arrived she is with the crew) and only while the owning NGO's
    access grant is live -- the same window in which the crew may post fixes
    at all. Caller holds the bypass, keyed on her own case. A point, a heading
    and how old it is; never the track, accuracy or speed."""
    if case.status not in (S.STATUS_DISPATCHED, S.STATUS_EN_ROUTE) or case.owner_ngo_id is None:
        return None

    if active_grant(case, case.owner_ngo_id) is None:
        return None
    position = latest_position(case)
    if position is None:
        return None
    now = now or timezone.now()
    age = now - position.recorded_at
    return {
        "latitude": float(position.latitude),
        "longitude": float(position.longitude),
        "heading_deg": position.heading_deg,
        "recorded_at": position.recorded_at,
        "stale": age > timedelta(minutes=settings.MOMCARE_AMBULANCE_POSITION_STALE_MINUTES),
    }


def destination_point(case: EmergencyCase) -> dict:
    """Where she is being taken: her own branch when the destination is her
    hospital, else the destination hospital's first active branch with
    coordinates (builder's call; the name is said). Read under the bypass --
    an NGO or her app cannot read hospital rows -- and only a name and a point
    leave."""
    from momcare_platform.core.locations.models import Location  # noqa: PLC0415
    from momcare_platform.core.patients.models import Patient  # noqa: PLC0415

    hospital_id = case.destination_organization_id
    if hospital_id is None:
        return {"name": case.destination_name or None, "located": False}
    with bypass_rls():
        location = None
        if case.patient_id is not None:
            patient = Patient.objects.filter(pk=case.patient_id).select_related("location").first()
            if patient is not None and patient.location.organization_id == hospital_id:
                location = patient.location
        if location is None or location.latitude is None:
            location = (
                Location.objects.filter(organization_id=hospital_id, is_active=True, latitude__isnull=False)
                .order_by("name")
                .first()
            )
    if location is None or location.latitude is None:
        return {"name": case.destination_name or None, "located": False}
    return {
        "name": f"{case.destination_name} - {location.name}" if case.destination_name else location.name,
        "located": True,
        "latitude": location.latitude,
        "longitude": location.longitude,
    }


def _route(position: AmbulancePosition, lat, lng) -> routing.RouteEstimate:
    """The provider's answer for this fix and target, cached briefly: her app
    and the portals poll, and a routing server must not be asked the same
    question every few seconds."""
    key = f"eta:{position.pk}:{Decimal(lat):.5f}:{Decimal(lng):.5f}:{routing.configured_provider()}"
    hit = cache.get(key)
    if isinstance(hit, dict):
        return routing.RouteEstimate(**hit)
    estimate = routing.route(position.latitude, position.longitude, lat, lng)
    cache.set(key, estimate.as_dict(), ETA_CACHE_SECONDS)
    return estimate


def eta_for(
    case: EmergencyCase,
    *,
    position: AmbulancePosition | None,
    pickup: EmergencyContact | None,
    now: datetime | None = None,
) -> dict | None:
    """The ETA block, or None when no vehicle is committed to the case.
    ``pickup`` is her contact row as the caller may read it (None when the
    caller may not). Never coordinates: time, distance, provider, and how old
    the last fix is."""
    if case.status not in S.VEHICLE_STATUSES:
        return None
    now = now or timezone.now()
    leg = LEG_TO_HER if case.status in (S.STATUS_DISPATCHED, S.STATUS_EN_ROUTE) else LEG_TO_HOSPITAL
    body: dict = {
        "leg": leg,
        "status": "ok",
        "eta_at": None,
        "minutes": None,
        "distance_km": None,
        "provider": None,
        "estimate": None,
        "basis": None,
        "fallback_reason": None,
        "last_fix_at": position.recorded_at if position is not None else None,
        "last_fix_age_seconds": (
            max(0, int((now - position.recorded_at).total_seconds())) if position is not None else None
        ),
        "stale": None,
        "destination": None,
    }
    if position is None:
        body["status"] = "no_position"
        return body
    body["stale"] = now - position.recorded_at > timedelta(minutes=settings.MOMCARE_AMBULANCE_POSITION_STALE_MINUTES)
    if leg == LEG_TO_HER:
        if pickup is None or pickup.latitude is None or pickup.longitude is None:
            body["status"] = "pickup_not_located"
            return body
        target_lat, target_lng = pickup.latitude, pickup.longitude
    else:
        destination = destination_point(case)
        body["destination"] = {"name": destination["name"], "located": destination["located"]}
        if not destination["located"]:
            body["status"] = "destination_not_located"
            return body
        target_lat, target_lng = destination["latitude"], destination["longitude"]
    estimate = _route(position, target_lat, target_lng)
    eta_at = position.recorded_at + timedelta(seconds=estimate.duration_seconds)
    body.update(
        {
            "eta_at": eta_at,
            "minutes": max(0, round((eta_at - now).total_seconds() / 60)),
            "distance_km": estimate.distance_km,
            "provider": estimate.provider,
            "estimate": estimate.estimate,
            "basis": estimate.basis,
            "fallback_reason": estimate.fallback_reason,
        }
    )
    return body


def fix_payload(position: AmbulancePosition) -> dict:
    return {
        "latitude": float(position.latitude),
        "longitude": float(position.longitude),
        "accuracy_m": position.accuracy_m,
        "speed_kmh": float(position.speed_kmh) if position.speed_kmh is not None else None,
        "heading_deg": position.heading_deg,
        "recorded_at": position.recorded_at,
        "source": position.source,
    }


def track(case: EmergencyCase) -> list[AmbulancePosition]:
    """The case's newest ``MAX_TRACK_POINTS`` fixes, oldest first (the owning
    NGO's own view; RLS admits it only through its live grant)."""
    rows = list(AmbulancePosition.objects.filter(case=case).order_by("-recorded_at")[:MAX_TRACK_POINTS])
    rows.reverse()
    return rows


# ── Retention ───────────────────────────────────────────────────────────────


def prune(*, days: int | None = None, dry_run: bool = False, now: datetime | None = None) -> int:
    """Delete a finished case's fixes once it ended more than ``days`` ago,
    keeping its first and last point (crew privacy, design N4). Caller holds
    the bypass: the trigger lets only the bypass delete a fix. Returns how
    many fixes go (or would go)."""
    days = retention.effective("ambulance_positions") if days is None else days
    cutoff = (now or timezone.now()) - timedelta(days=days)
    finished = EmergencyCase.objects.filter(status__in=S.FINAL_STATUSES).filter(
        Q(closed_at__lt=cutoff) | Q(cancelled_at__lt=cutoff)
    )
    first = AmbulancePosition.objects.filter(case=OuterRef("case")).order_by("recorded_at").values("recorded_at")[:1]
    last = AmbulancePosition.objects.filter(case=OuterRef("case")).order_by("-recorded_at").values("recorded_at")[:1]
    doomed = (
        AmbulancePosition.objects.filter(case__in=finished)
        .annotate(first=Subquery(first), last=Subquery(last))
        .filter(recorded_at__gt=F("first"), recorded_at__lt=F("last"))
    )
    count = doomed.count()
    if count and not dry_run:
        AmbulancePosition.objects.filter(pk__in=list(doomed.values_list("pk", flat=True))).delete()
    return count
