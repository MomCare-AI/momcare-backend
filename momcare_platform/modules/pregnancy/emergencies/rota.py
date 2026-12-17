"""The crew rota and training / certification records (Phase 22, design N7).

**Rota.** A ``CrewShift`` puts one crew member on duty (on an ambulance, or on
call without one) from one time to another. Two live shifts of one person never
overlap: every write locks the crew member's row first and then looks for a
clash, so two coordinators booking the same driver at once are serialised and
the second is refused (no ``btree_gist`` exclusion constraint needed). "On duty
now" is derived from the rota on read; the ambulance's own status (available /
off) is a person's to set and is never changed by the rota.

**Training.** A ``TrainingRecord`` is a course a crew member or one of the
NGO's own accounts completed, with its certificate number and expiry. Whether
it is valid, expiring (within ``MOMCARE_TRAINING_EXPIRY_WARNING_DAYS``) or
expired is derived from the date; the ``generate_ngo_tasks`` sweep opens one
``certification_expiring`` task per record for a coordinator. Someone other
than the holder verifies a record. No certificate files in v1.

Every function runs inside the NGO's session (``app.current_ngo_id``); the
views scope every lookup to the caller's NGO first.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from momcare_platform.modules.pregnancy.emergencies.models import Ambulance, CrewMember, CrewShift, TrainingRecord

# Builder's call: one shift is at most a day; a longer stretch is entered as
# consecutive shifts, so "on duty" never silently covers a whole week.
MAX_SHIFT = timedelta(hours=24)
EDITABLE_SHIFT_FIELDS = ("ambulance", "role", "starts_at", "ends_at", "note")
# Changing what was certified clears its verification (it must be checked again).
VERIFIED_FIELDS = ("course", "provider", "certificate_number", "completed_on", "expires_on")

STATUS_VALID = "valid"
STATUS_EXPIRING = "expiring"
STATUS_EXPIRED = "expired"
STATUS_NO_EXPIRY = "no_expiry"


class RotaError(Exception):
    def __init__(self, message: str, code: str = "invalid", status: int = 400, field: str | None = None, **extra):
        super().__init__(message)
        self.code = code
        self.status = status
        self.field = field
        self.extra = extra


# ── Shifts ──────────────────────────────────────────────────────────────────


def _check_times(starts_at: datetime, ends_at: datetime) -> None:
    if not (1900 <= starts_at.year and ends_at.year <= 2100):
        # 9999-12-31 overflowed the clash message's local time (a 500).
        raise RotaError("Enter a shift between 1900 and 2100.", "invalid_times", field="starts_at")
    if ends_at <= starts_at:
        raise RotaError("A shift ends after it starts.", "invalid_times", field="ends_at")
    if ends_at - starts_at > MAX_SHIFT:
        raise RotaError(
            "A shift is at most 24 hours; enter a longer stretch as several shifts.", "too_long", field="ends_at"
        )


def _clash(crew_member: CrewMember, starts_at: datetime, ends_at: datetime, *, exclude=None) -> CrewShift | None:
    queryset = CrewShift.objects.filter(
        crew_member=crew_member,
        status=CrewShift.STATUS_SCHEDULED,
        starts_at__lt=ends_at,
        ends_at__gt=starts_at,
    )
    if exclude is not None:
        queryset = queryset.exclude(pk=exclude.pk)
    return queryset.order_by("starts_at").first()


def _refuse_clash(clash: CrewShift | None) -> None:
    if clash is not None:
        raise RotaError(
            # The zone is named: this text is read next to a rota drawn in the
            # reader's own local time, and an unlabelled UTC time looked like a
            # wrong one (five hours off in Pakistan).
            f"This person is already on a shift from {timezone.localtime(clash.starts_at):%d %b %H:%M %Z} to "
            f"{timezone.localtime(clash.ends_at):%d %b %H:%M %Z}.",
            "shift_overlap",
            409,
            field="starts_at",
            clashing_shift_id=str(clash.pk),
        )


@transaction.atomic
def create_shift(
    ngo_id,
    *,
    crew_member: CrewMember,
    ambulance: Ambulance | None,
    starts_at: datetime,
    ends_at: datetime,
    role: str = "",
    note: str = "",
    by=None,
) -> CrewShift:
    _check_times(starts_at, ends_at)
    person = CrewMember.objects.select_for_update().get(pk=crew_member.pk)
    if not person.is_active:
        raise RotaError("This crew member is deactivated.", "crew_inactive", field="crew_member")
    if ambulance is not None and not ambulance.is_active:
        raise RotaError("This ambulance is out of the fleet.", "ambulance_inactive", field="ambulance")
    _refuse_clash(_clash(person, starts_at, ends_at))
    return CrewShift.objects.create(
        ngo_id=ngo_id,
        crew_member=person,
        ambulance=ambulance,
        role=role or person.role,
        starts_at=starts_at,
        ends_at=ends_at,
        note=(note or "").strip()[:300],
        created_by=by,
    )


@transaction.atomic
def update_shift(shift: CrewShift, data: dict) -> CrewShift:
    """Move, re-assign or annotate a scheduled shift that has not ended."""
    person = CrewMember.objects.select_for_update().get(pk=shift.crew_member_id)
    if not person.is_active:
        raise RotaError("This crew member is deactivated.", "crew_inactive", field="crew_member")
    locked = CrewShift.objects.select_for_update().get(pk=shift.pk)
    if locked.status != CrewShift.STATUS_SCHEDULED:
        raise RotaError("A cancelled shift cannot be edited.", "cancelled", 409)
    if locked.ends_at <= timezone.now():
        raise RotaError("A shift that has ended is part of the record; it cannot be edited.", "ended", 409)
    for field in EDITABLE_SHIFT_FIELDS:
        if field in data:
            value = data[field]
            setattr(locked, field, value.strip() if isinstance(value, str) else value)
    if locked.ambulance is not None and "ambulance" in data and not locked.ambulance.is_active:
        raise RotaError("This ambulance is out of the fleet.", "ambulance_inactive", field="ambulance")
    _check_times(locked.starts_at, locked.ends_at)
    _refuse_clash(_clash(person, locked.starts_at, locked.ends_at, exclude=locked))
    locked.role = locked.role or person.role
    locked.save()
    return locked


@transaction.atomic
def cancel_shift(shift: CrewShift, *, reason: str) -> CrewShift:
    locked = CrewShift.objects.select_for_update().get(pk=shift.pk)
    if locked.status != CrewShift.STATUS_SCHEDULED:
        raise RotaError("This shift is already cancelled.", "already_cancelled", 409)
    cleaned = (reason or "").strip()
    if not cleaned:
        raise RotaError("Say why the shift is cancelled.", "reason_required", field="reason")
    locked.status, locked.cancelled_at, locked.cancel_reason = CrewShift.STATUS_CANCELLED, timezone.now(), cleaned
    locked.save(update_fields=["status", "cancelled_at", "cancel_reason", "updated_at"])
    return locked


@transaction.atomic
def release_crew(member: CrewMember, *, reason: str) -> None:
    """A deactivated crew member's rota: shifts not yet started are cancelled
    and a running one ends now (review batch 52: they stayed "on duty" and the
    ambulance read as crewed). Ended shifts stay as the record."""
    now = timezone.now()
    note = f"Crew member deactivated: {(reason or '').strip()}"[:300]
    live = CrewShift.objects.select_for_update().filter(
        crew_member=member, status=CrewShift.STATUS_SCHEDULED, ends_at__gt=now
    )
    for shift in live:
        if shift.starts_at >= now:
            shift.status, shift.cancelled_at, shift.cancel_reason = CrewShift.STATUS_CANCELLED, now, note
            shift.save(update_fields=["status", "cancelled_at", "cancel_reason", "updated_at"])
        else:
            shift.ends_at = now
            shift.save(update_fields=["ends_at", "updated_at"])


def on_duty(shift: CrewShift, now: datetime | None = None) -> bool:
    now = now or timezone.now()
    return shift.status == CrewShift.STATUS_SCHEDULED and shift.starts_at <= now < shift.ends_at


def day_bounds(day: date) -> tuple[datetime, datetime]:
    tz = timezone.get_current_timezone()
    start = datetime.combine(day, time.min, tzinfo=tz)
    return start, start + timedelta(days=1)


def shifts_overlapping(queryset, start: datetime, end: datetime):
    return queryset.filter(status=CrewShift.STATUS_SCHEDULED, starts_at__lt=end, ends_at__gt=start)


def shift_payload(shift: CrewShift, *, now: datetime | None = None) -> dict:
    crew = shift.crew_member
    ambulance = shift.ambulance
    return {
        "id": str(shift.pk),
        "crew_member": {"id": str(crew.pk), "name": crew.name, "role": crew.role},
        "ambulance": (
            {"id": str(ambulance.pk), "registration_number": ambulance.registration_number}
            if ambulance is not None
            else None
        ),
        "role": shift.role,
        "role_label": shift.get_role_display(),
        "starts_at": shift.starts_at,
        "ends_at": shift.ends_at,
        "status": shift.status,
        "on_duty_now": on_duty(shift, now),
        "note": shift.note,
        "cancelled_at": shift.cancelled_at,
        "cancel_reason": shift.cancel_reason or None,
        "created_at": shift.created_at,
    }


def rota_payload(shifts: list[CrewShift], ambulances: list[Ambulance], *, day: date) -> dict:
    """One day of the rota, by ambulance (and "on call" for shifts without
    one), with who is on duty now."""
    now = timezone.now()
    # "Now" only means something on today's rota (another day read "uncovered").
    is_today = day == timezone.localdate(now)
    by_vehicle: dict = {a.pk: [] for a in ambulances}
    on_call: list[CrewShift] = []
    for shift in shifts:
        # A shift on an ambulance that has left the fleet is listed with the
        # on-call ones (it carries its registration), never dropped.
        (by_vehicle[shift.ambulance_id] if shift.ambulance_id in by_vehicle else on_call).append(shift)
    vehicles = []
    for ambulance in ambulances:
        rows = by_vehicle.get(ambulance.pk, [])
        vehicles.append(
            {
                "ambulance": {
                    "id": str(ambulance.pk),
                    "registration_number": ambulance.registration_number,
                    "status": ambulance.status,
                },
                "shifts": [shift_payload(s, now=now) for s in rows],
                "on_duty_now": [s.crew_member.name for s in rows if on_duty(s, now)] if is_today else None,
                "uncovered_now": (not any(on_duty(s, now) for s in rows)) if is_today else None,
            }
        )
    return {
        "date": day,
        "generated_at": now,
        "ambulances": vehicles,
        "on_call": [shift_payload(s, now=now) for s in on_call],
        "note": "On duty is read from the rota; an ambulance's own status (available / off) is set by a person.",
    }


# ── Training records ────────────────────────────────────────────────────────


def warning_days() -> int:
    return settings.MOMCARE_TRAINING_EXPIRY_WARNING_DAYS


def record_status(record: TrainingRecord, today: date | None = None) -> str:
    today = today or timezone.localdate()
    if record.expires_on is None:
        return STATUS_NO_EXPIRY
    if record.expires_on < today:
        return STATUS_EXPIRED
    if record.expires_on <= today + timedelta(days=warning_days()):
        return STATUS_EXPIRING
    return STATUS_VALID


def expiring(queryset, *, today: date | None = None, days: int | None = None):
    """Active records whose certificate expires within ``days`` (already
    expired ones included: they need renewing most)."""
    today = today or timezone.localdate()
    days = warning_days() if days is None else days
    # A holder who has left (crew deactivated, account deactivated) needs no refresher.
    return (
        queryset.filter(is_active=True, expires_on__isnull=False, expires_on__lte=today + timedelta(days=days))
        .exclude(crew_member__is_active=False)
        .exclude(user__is_active=False)
    )


def _check_dates(completed_on: date, expires_on: date | None) -> None:
    if completed_on > timezone.localdate():
        raise RotaError("A course is recorded once completed.", "completed_in_future", field="completed_on")
    if expires_on is not None and expires_on < completed_on:
        raise RotaError("A certificate expires after it was earned.", "invalid_dates", field="expires_on")


def create_record(
    ngo_id,
    *,
    crew_member: CrewMember | None,
    user,
    course: str,
    provider: str,
    certificate_number: str,
    completed_on: date,
    expires_on: date | None,
    note: str,
    by,
) -> TrainingRecord:
    if (crew_member is None) == (user is None):
        raise RotaError(
            "Name the person: a crew member or one of your NGO's accounts.", "holder_required", field="holder"
        )
    _check_dates(completed_on, expires_on)
    return TrainingRecord.objects.create(
        ngo_id=ngo_id,
        crew_member=crew_member,
        user=user,
        course=course.strip(),
        provider=(provider or "").strip(),
        certificate_number=(certificate_number or "").strip(),
        completed_on=completed_on,
        expires_on=expires_on,
        note=(note or "").strip()[:500],
        created_by=by,
    )


@transaction.atomic
def update_record(record: TrainingRecord, data: dict) -> TrainingRecord:
    locked = TrainingRecord.objects.select_for_update().get(pk=record.pk)
    if not locked.is_active:
        raise RotaError("This record was withdrawn; it cannot be edited.", "withdrawn", 409)
    changed = []
    for field in (*VERIFIED_FIELDS, "note"):
        if field in data:
            value = data[field]
            value = value.strip() if isinstance(value, str) else value
            if getattr(locked, field) != value:
                setattr(locked, field, value)
                changed.append(field)
    _check_dates(locked.completed_on, locked.expires_on)
    if any(field in VERIFIED_FIELDS for field in changed) and locked.verified_at is not None:
        locked.verified_by, locked.verified_at = None, None
    locked.save()
    return locked


def account_link_changed(member) -> int:
    """The crew member's account changed: a verification given while someone
    else held the link is no longer independent of the holder. Review batch 62:
    unlink yourself, verify your own record, link yourself back -- the record
    read "verified by" its own holder. Returns how many were cleared."""
    return TrainingRecord.objects.filter(crew_member=member, verified_at__isnull=False).update(
        verified_by=None, verified_at=None, updated_at=timezone.now()
    )


def _holder_is(record: TrainingRecord, user) -> bool:
    if record.user_id is not None:
        return record.user_id == user.pk
    return record.crew_member is not None and record.crew_member.user_id == user.pk


@transaction.atomic
def verify_record(record: TrainingRecord, *, by) -> TrainingRecord:
    """Someone of the NGO checked the certificate. Never the holder."""
    locked = TrainingRecord.objects.select_for_update(of=("self",)).select_related("crew_member").get(pk=record.pk)
    if not locked.is_active:
        raise RotaError("This record was withdrawn.", "withdrawn", 409)
    if _holder_is(locked, by):
        raise RotaError("Someone other than the holder verifies a certificate.", "own_record", 403)
    if locked.verified_at is not None:
        raise RotaError("Already verified.", "already_verified", 409)
    locked.verified_by, locked.verified_at = by, timezone.now()
    locked.save(update_fields=["verified_by", "verified_at", "updated_at"])
    return locked


@transaction.atomic
def withdraw_record(record: TrainingRecord, *, by, reason: str) -> TrainingRecord:
    """Entered in error, or no longer held: kept, marked inactive; its open
    task is cancelled."""
    from momcare_platform.modules.pregnancy.bands.models import NgoTask  # noqa: PLC0415

    if not record.is_active:
        raise RotaError("This record was already withdrawn.", "already_withdrawn", 409)
    cleaned = (reason or "").strip()
    if not cleaned:
        raise RotaError("Say why the record is withdrawn.", "reason_required", field="reason")
    record.deactivate(by=by, reason=cleaned[:500])
    NgoTask.objects.filter(training_record=record, status__in=NgoTask.OPEN_STATUSES).update(
        status=NgoTask.STATUS_CANCELLED, resolution_note="Training record withdrawn", updated_at=timezone.now()
    )
    return record


def holder_name(record: TrainingRecord) -> str:
    if record.crew_member is not None:
        return record.crew_member.name
    user = record.user
    return (user.full_name or user.email) if user is not None else ""


def record_payload(record: TrainingRecord, *, today: date | None = None) -> dict:
    verifier = record.verified_by
    return {
        "id": str(record.pk),
        "holder": (
            {"kind": "crew_member", "id": str(record.crew_member_id), "name": holder_name(record)}
            if record.crew_member_id
            else {"kind": "user", "id": str(record.user_id), "name": holder_name(record)}
        ),
        "course": record.course,
        "provider": record.provider,
        "certificate_number": record.certificate_number,
        "completed_on": record.completed_on,
        "expires_on": record.expires_on,
        "status": record_status(record, today),
        "days_to_expiry": (record.expires_on - (today or timezone.localdate())).days if record.expires_on else None,
        "verified": record.verified_at is not None,
        "verified_by": (
            {"id": str(verifier.pk), "name": verifier.full_name or verifier.email} if verifier is not None else None
        ),
        "verified_at": record.verified_at,
        "note": record.note,
        "is_active": record.is_active,
        "withdrawn_reason": record.deactivation_reason or None,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
    }


def holder_filter(params) -> Q:
    """``?crew_member=`` / ``?user=`` as a Q (ids validated by the caller)."""
    q = Q()
    if params.get("crew_member"):
        q &= Q(crew_member_id=params["crew_member"])
    if params.get("user"):
        q &= Q(user_id=params["user"])
    return q
