"""Slots, booking, rescheduling, cancelling, no-shows and reminders."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from momcare_platform.core.common import email_templates
from momcare_platform.core.common.gating import feature_enabled, require_feature
from momcare_platform.core.common.people import related_or_none
from momcare_platform.core.common.timezones import UTC, resolve_location_tz
from momcare_platform.core.notifications import recipients
from momcare_platform.core.notifications.channels import EMAIL, IN_APP, EmailContent, notify
from momcare_platform.core.notifications.models import EmailOutbox, Notification
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.appointments import video
from momcare_platform.modules.pregnancy.appointments.models import (
    MODE_VIDEO,
    TYPE_CHOICES,
    Appointment,
    AvailabilitySlot,
)

logger = logging.getLogger(__name__)

# MC-031: one reminder, 24 hours before.
REMINDER_LEAD = timedelta(hours=24)
# How far back a no-show stays a care activity, unless she books again first.
NO_SHOW_FOLLOW_UP_WINDOW = timedelta(days=30)
TYPE_LABELS = dict(TYPE_CHOICES)


# Phase 19 (design C10): a video link works from 15 minutes before the start
# to 30 minutes after the end, and only from the two join endpoints.
JOIN_OPENS_BEFORE = timedelta(minutes=15)
JOIN_CLOSES_AFTER = timedelta(minutes=30)
TELECONSULT = "teleconsult"


class AppointmentError(Exception):
    """A business rule said no (409)."""


class VideoTermsRequired(Exception):
    """A video booking without her acknowledgement of the video-call terms (400)."""

    def __init__(self, message: str = "Confirm the video-call terms (video_terms_acknowledged: true)."):
        super().__init__(message)


class JoinRefused(Exception):
    """The join link is not available now (409, with a code)."""

    def __init__(self, message: str, code: str, **extra):
        super().__init__(message)
        self.code = code
        self.extra = extra

    def body(self) -> dict:
        return {"detail": str(self), "code": self.code, **self.extra}


def label_for(appointment) -> str:
    label = TYPE_LABELS[appointment.appointment_type]
    return f"{label}, video call" if appointment.mode == MODE_VIDEO else label


def slot_taken_q():
    return Exists(Appointment.objects.filter(slot=OuterRef("pk"), status__in=Appointment.HOLDS_SLOT))


# A slot is only as bookable as the doctor and the branch behind it: a
# deactivated doctor's or closed branch's open slots stayed bookable, and nobody
# was there to see the appointment.
BOOKABLE_STAFF_AND_BRANCH = {
    "staff__is_active": True,
    "staff__user__is_active": True,
    "location__is_active": True,
}


def bookable_slots(queryset):
    """Active, in the future, not already held by an appointment, and with an
    active doctor at an open branch."""
    return queryset.filter(is_active=True, starts_at__gt=timezone.now(), **BOOKABLE_STAFF_AND_BRANCH).exclude(
        slot_taken_q()
    )


def local_when(moment, location) -> str:
    tz = resolve_location_tz(location)
    return timezone.localtime(moment, tz).strftime("%a %d %b %Y, %H:%M")


def _staff_user(appointment_or_slot):
    staff = appointment_or_slot.staff
    user = staff.user if staff is not None else None
    return [user] if user is not None and user.is_active and staff.is_active else []


# ── Slots ─────────────────────────────────────────────────────────────────────


def overlaps(a_start, a_end, b_start, b_end) -> bool:
    """Two stretches of time overlap (touching ends do not). ``_overlap_q`` is
    the same rule in SQL; the weekly create applies it in Python to the rows
    one query fetched."""
    return a_start < b_end and a_end > b_start


def _overlap_q(starts_at, ends_at) -> Q:
    return Q(starts_at__lt=ends_at, ends_at__gt=starts_at)


def _overlapping(staff, starts_at, ends_at, *, exclude_pk=None):
    queryset = AvailabilitySlot.objects.filter(_overlap_q(starts_at, ends_at), staff=staff, is_active=True)
    if exclude_pk is not None:
        queryset = queryset.exclude(pk=exclude_pk)
    return queryset.exists()


# A slot this far ahead at most: a year-9999 slot overflowed the reminder and
# join-window arithmetic (500 on booking and on her list).
MAX_SLOT_AHEAD = timedelta(days=730)
MAX_SLOT_AHEAD_MESSAGE = "A slot can be at most two years ahead."
MAX_SLOT_LENGTH = timedelta(hours=12)
MAX_SLOT_LENGTH_MESSAGE = "A slot is at most 12 hours long."


def slot_time_problem(starts_at, ends_at, *, now: datetime | None = None) -> tuple[str, str] | None:
    """A new slot's time rules, as ``(field, message)`` or None: the single
    create and the weekly create both ask this, so there is one set of rules."""
    now = now or timezone.now()
    if ends_at <= starts_at:
        return "ends_at", "Must be after the start."
    if starts_at <= now:
        return "starts_at", "Must be in the future."
    if starts_at > now + MAX_SLOT_AHEAD:
        return "starts_at", MAX_SLOT_AHEAD_MESSAGE
    if ends_at - starts_at > MAX_SLOT_LENGTH:
        return "ends_at", MAX_SLOT_LENGTH_MESSAGE
    return None


def _lock_staff(staff) -> None:
    """Lock the staff row so two overlapping slots cannot be created at once
    (the single create, the weekly create and a PATCH all take it)."""
    type(staff).objects.select_for_update().filter(pk=staff.pk).first()


def _new_slot(*, location, staff, starts_at, ends_at, appointment_type: str, notes: str, by, mode: str):
    return AvailabilitySlot(
        organization_id=location.organization_id,
        location=location,
        staff=staff,
        starts_at=starts_at,
        ends_at=ends_at,
        appointment_type=appointment_type,
        notes=notes,
        mode=mode,
        created_by=by,
    )


@transaction.atomic
def create_slot(
    *, location, staff, starts_at, ends_at, appointment_type: str, notes: str, by, mode: str = "in_person"
) -> AvailabilitySlot:
    if mode == MODE_VIDEO:
        require_feature(TELECONSULT, location.organization_id)
    _lock_staff(staff)
    if _overlapping(staff, starts_at, ends_at):
        raise AppointmentError("This overlaps another slot of the same staff member.")
    slot = _new_slot(
        location=location,
        staff=staff,
        starts_at=starts_at,
        ends_at=ends_at,
        appointment_type=appointment_type,
        notes=notes,
        by=by,
        mode=mode,
    )
    slot.save(force_insert=True)
    return slot


# ── Weekly availability (many slots at once) ──────────────────────────────────

MAX_WEEKLY_SLOTS = 500
MAX_WEEKLY_DAYS = 56
WEEKLY_PREVIEW_COUNT = 20


class SlotRuleError(Exception):
    """A generated slot broke one of ``slot_time_problem``'s rules (400)."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


def _wall_time_exists(local: datetime) -> bool:
    """False for a wall-clock time inside a spring-forward gap (e.g. 02:30 on
    the night the clocks go from 02:00 to 03:00): it never happens there."""
    round_trip = local.astimezone(UTC).astimezone(local.tzinfo)
    return round_trip.replace(tzinfo=None) == local.replace(tzinfo=None)


def weekly_slot_times(
    *, tz, days_of_week, start_time, end_time, slot_minutes: int, from_date, to_date
) -> list[tuple[datetime, datetime]]:
    """Back-to-back slots from ``start_time`` on each chosen weekday (Monday = 0)
    between the two dates, in the location's zone ``tz``, as aware UTC
    ``(starts_at, ends_at)``. Fitting is judged on the wall clock: a last slot
    that would end after ``end_time`` is dropped. Each slot lasts exactly
    ``slot_minutes``. Around a clock change: a wall time that does not exist
    that day (spring forward) is dropped; a repeated one (fall back) is its
    first occurrence (``fold=0``)."""
    step = timedelta(minutes=slot_minutes)
    wanted = set(days_of_week)
    times: list[tuple[datetime, datetime]] = []
    for offset in range((to_date - from_date).days + 1):
        day = from_date + timedelta(days=offset)
        if day.weekday() not in wanted:
            continue
        wall = datetime.combine(day, start_time)
        last_end = datetime.combine(day, end_time)
        while wall + step <= last_end:
            local = wall.replace(tzinfo=tz, fold=0)
            if _wall_time_exists(local):
                starts_at = local.astimezone(UTC)
                times.append((starts_at, starts_at + step))
            wall += step
    return times


@transaction.atomic
def create_weekly_slots(
    *,
    location,
    staff,
    times: list[tuple[datetime, datetime]],
    appointment_type: str,
    notes: str,
    by,
    mode: str = "in_person",
    preview: bool = False,
) -> dict:
    """Many slots of one staff member at one location, through the single
    create's rules: the teleconsult switch for video, ``slot_time_problem`` per
    slot, the staff-row lock and the same overlap rule -- except that a slot in
    the past or overlapping an active slot of the same staff member (or an
    earlier one of this batch) is skipped and counted, never an error. The
    single create inserts the row and nothing else (no signal, no notice), so
    one ``bulk_create`` is the same write. ``preview`` saves nothing."""
    if len(times) > MAX_WEEKLY_SLOTS:
        raise ValueError("too many slots")  # the view refuses first (400 too_many_slots)
    if mode == MODE_VIDEO:
        require_feature(TELECONSULT, location.organization_id)
    now = timezone.now()
    future = [(s, e) for s, e in times if s > now]
    skipped_past = len(times) - len(future)
    for starts_at, ends_at in future:
        problem = slot_time_problem(starts_at, ends_at, now=now)
        if problem is not None:
            raise SlotRuleError(*problem)
    if not preview:
        _lock_staff(staff)
    taken: list[tuple[datetime, datetime]] = []
    if future:
        taken = list(
            AvailabilitySlot.objects.filter(
                _overlap_q(min(s for s, _ in future), max(e for _, e in future)), staff=staff, is_active=True
            ).values_list("starts_at", "ends_at")
        )
    new: list[AvailabilitySlot] = []
    skipped_existing = 0
    for starts_at, ends_at in future:
        if any(overlaps(starts_at, ends_at, s, e) for s, e in taken):
            skipped_existing += 1
            continue
        taken.append((starts_at, ends_at))
        new.append(
            _new_slot(
                location=location,
                staff=staff,
                starts_at=starts_at,
                ends_at=ends_at,
                appointment_type=appointment_type,
                notes=notes,
                by=by,
                mode=mode,
            )
        )
    if not preview and new:
        AvailabilitySlot.objects.bulk_create(new)
    return {
        "created": len(new),
        "skipped_existing": skipped_existing,
        "skipped_past": skipped_past,
        "total_requested": len(times),
        "first": [{"starts_at": slot.starts_at, "ends_at": slot.ends_at} for slot in new[:WEEKLY_PREVIEW_COUNT]],
    }


def slot_is_held(slot: AvailabilitySlot) -> bool:
    return slot.appointments.filter(status__in=Appointment.HOLDS_SLOT).exists()


@transaction.atomic
def update_slot(slot: AvailabilitySlot, *, changes: dict) -> AvailabilitySlot:
    # The staff rows first (the old and any new one, in id order), then the
    # slot: create_slot's lock, so two PATCHes, or a PATCH and a POST, cannot
    # both pass the overlap check and leave one clinician two slots at once.
    staff_ids = {slot.staff_id, getattr(changes.get("staff"), "pk", slot.staff_id)}
    staff_model = AvailabilitySlot._meta.get_field("staff").related_model
    list(
        staff_model._default_manager.select_for_update()
        .filter(pk__in=staff_ids)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    slot = AvailabilitySlot.objects.select_for_update().get(pk=slot.pk)
    moving = any(k in changes for k in ("starts_at", "ends_at", "staff", "location", "mode"))
    if changes.get("mode") == MODE_VIDEO:
        require_feature(TELECONSULT, slot.organization_id)
    if moving and slot_is_held(slot):
        raise AppointmentError("This slot is booked. Cancel or move the appointment before changing its time.")
    for key, value in changes.items():
        setattr(slot, key, value)
    if slot.ends_at <= slot.starts_at:
        raise AppointmentError("The slot must end after it starts.")
    if slot.ends_at - slot.starts_at > MAX_SLOT_LENGTH:
        # The POST's rule; a PATCH stretched one slot over the doctor's month.
        raise AppointmentError(MAX_SLOT_LENGTH_MESSAGE)
    if moving and _overlapping(slot.staff, slot.starts_at, slot.ends_at, exclude_pk=slot.pk):
        raise AppointmentError("This overlaps another slot of the same staff member.")
    slot.save()
    return slot


@transaction.atomic
def withdraw_slot(slot: AvailabilitySlot, *, by) -> None:
    slot = AvailabilitySlot.objects.select_for_update().get(pk=slot.pk)
    if slot.appointments.filter(status=Appointment.STATUS_BOOKED).exists():
        raise AppointmentError("This slot is booked. Cancel the appointment first.")
    slot.deactivate(by=by, reason="Withdrawn")


# ── Booking ───────────────────────────────────────────────────────────────────


def _locked_bookable(slot_pk, organization_id) -> AvailabilitySlot:
    slot = (
        # of=("self",): the slot only; FOR UPDATE on the joined branch and
        # clinician rows made every booking at a branch wait for each other.
        AvailabilitySlot.objects.select_for_update(of=("self",))
        .filter(pk=slot_pk, organization_id=organization_id)
        .select_related("location", "staff__user")
        .first()
    )
    if slot is None:
        raise LookupError("Slot not found.")
    if (
        not slot.is_active
        or slot.starts_at <= timezone.now()
        or not (slot.staff.is_active and slot.staff.user.is_active and slot.location.is_active)
    ):
        raise AppointmentError("This slot is no longer available.")
    if slot_is_held(slot):
        raise AppointmentError("This slot has just been booked by someone else. Please choose another.")
    return slot


def _resolve_type(slot: AvailabilitySlot, requested: str | None) -> str:
    if slot.appointment_type:
        if requested and requested != slot.appointment_type:
            raise AppointmentError(f"This slot is for {TYPE_LABELS[slot.appointment_type].lower()} only.")
        return slot.appointment_type
    if not requested:
        raise AppointmentError("Choose the type of appointment.")
    return requested


def video_terms_for(slot, *, terms: dict | None, by, carried_from: Appointment | None = None) -> dict:
    """The video columns of a booking into ``slot`` (empty for in person).
    Her acknowledgement is per booking (design X5): from this request, or
    carried from the video appointment being moved; never assumed."""
    if slot.mode != MODE_VIDEO:
        return {}
    require_feature(TELECONSULT, slot.organization_id)
    terms = terms or {}
    if terms.get("acknowledged") is True:
        version = terms.get("version") or video.current_terms_version()
        ack = {
            "video_terms_version": version,
            "video_terms_acknowledged_at": timezone.now(),
            "video_terms_acknowledged_by": by,
        }
    elif carried_from is not None and carried_from.video_terms_acknowledged_at is not None:
        ack = {
            "video_terms_version": carried_from.video_terms_version,
            "video_terms_acknowledged_at": carried_from.video_terms_acknowledged_at,
            "video_terms_acknowledged_by": carried_from.video_terms_acknowledged_by,
        }
    else:
        raise VideoTermsRequired()
    room_provider = video.provider()
    return {"mode": MODE_VIDEO, "video_provider": room_provider.name, "video_room": room_provider.new_room(), **ack}


def _create(
    slot, *, patient, pregnancy, appointment_type, reason, by, rescheduled_from=None, video_fields: dict | None = None
) -> Appointment:
    try:
        with transaction.atomic():
            return Appointment.objects.create(
                organization_id=slot.organization_id,
                patient=patient,
                pregnancy=pregnancy,
                slot=slot,
                location=slot.location,
                staff=slot.staff,
                appointment_type=appointment_type,
                starts_at=slot.starts_at,
                ends_at=slot.ends_at,
                reason=reason,
                booked_by=by,
                rescheduled_from=rescheduled_from,
                **(video_fields or {}),
            )
    except IntegrityError as exc:
        # The partial unique index: another booking won the race.
        raise AppointmentError("This slot has just been booked by someone else. Please choose another.") from exc


@transaction.atomic
def book(
    *, slot_id, patient, pregnancy, appointment_type: str | None, reason: str, by, video_terms: dict | None = None
) -> Appointment:
    slot = _locked_bookable(slot_id, patient.organization_id)
    appointment = _create(
        slot,
        patient=patient,
        pregnancy=pregnancy,
        appointment_type=_resolve_type(slot, appointment_type),
        reason=reason,
        by=by,
        video_fields=video_terms_for(slot, terms=video_terms, by=by),
    )
    _tell(appointment, Notification.TYPE_APPOINTMENT_BOOKED, by=by, what="booked")
    return appointment


@transaction.atomic
def reschedule(
    appointment: Appointment, *, slot_id, by, reason: str | None = None, video_terms: dict | None = None
) -> Appointment:
    appointment = Appointment.objects.select_for_update().get(pk=appointment.pk)
    if appointment.status != Appointment.STATUS_BOOKED or appointment.starts_at <= timezone.now():
        raise AppointmentError("Only an upcoming booked appointment can be moved.")
    if not appointment.patient.is_active:
        # Booking refuses a closed record; moving one booked a new slot for it.
        raise AppointmentError("This patient's record is deactivated.")
    slot = _locked_bookable(slot_id, appointment.organization_id)
    # A new room for the new time; her acknowledgement carries over from a video booking.
    video_fields = video_terms_for(slot, terms=video_terms, by=by, carried_from=appointment)
    appointment.status = Appointment.STATUS_RESCHEDULED
    appointment.save(update_fields=["status", "updated_at"])
    new = _create(
        slot,
        patient=appointment.patient,
        pregnancy=appointment.pregnancy,
        appointment_type=_resolve_type(slot, appointment.appointment_type),
        reason=appointment.reason if reason is None else reason,
        by=by,
        rescheduled_from=appointment,
        video_fields=video_fields,
    )
    _tell(new, Notification.TYPE_APPOINTMENT_RESCHEDULED, by=by, what="moved")
    # Review batch 65: moved by her to another clinician, the one she left
    # still held "she booked" as their last word on it.
    patient = related_or_none(appointment, "patient")
    if patient is not None and by is not None and by.pk == patient.user_id and appointment.staff_id != new.staff_id:
        when = local_when(appointment.starts_at, appointment.location)
        notify(
            _staff_user(appointment),
            notification_type=Notification.TYPE_APPOINTMENT_CANCELLED,
            text=f"{patient.full_name} moved her appointment ({label_for(appointment)}) on {when} "
            "to another clinician.",
            target_kind=Notification.TARGET_APPOINTMENT,
            target_id=appointment.pk,
        )
    return new


def cancel_upcoming_for_patient(patient, *, reason: str) -> int:
    """Her booked visits that have not happened yet, each cancelled through
    ``cancel`` (the slot is freed). Review batch 65: closing her record or her
    account left them booked -- the slot held, the video link served."""
    upcoming = Appointment.objects.filter(
        patient=patient, status=Appointment.STATUS_BOOKED, starts_at__gt=timezone.now()
    )
    count = 0
    for appointment in upcoming:
        cancel(appointment, by=None, reason=reason)
        count += 1
    return count


@transaction.atomic
def cancel(appointment: Appointment, *, by, reason: str = "") -> Appointment:
    appointment = Appointment.objects.select_for_update().get(pk=appointment.pk)
    if appointment.status != Appointment.STATUS_BOOKED:
        raise AppointmentError("Only a booked appointment can be cancelled.")
    appointment.status = Appointment.STATUS_CANCELLED
    appointment.cancelled_at = timezone.now()
    appointment.cancelled_by = by
    appointment.cancel_reason = reason
    appointment.save(update_fields=["status", "cancelled_at", "cancelled_by", "cancel_reason", "updated_at"])
    _tell(appointment, Notification.TYPE_APPOINTMENT_CANCELLED, by=by, what="cancelled")
    return appointment


@transaction.atomic
def mark_no_show(appointment: Appointment, *, by) -> Appointment:
    appointment = Appointment.objects.select_for_update().get(pk=appointment.pk)
    if appointment.status != Appointment.STATUS_BOOKED:
        raise AppointmentError("Only a booked appointment can be marked as not attended.")
    if appointment.starts_at > timezone.now():
        raise AppointmentError("The appointment has not started yet.")
    appointment.status = Appointment.STATUS_NO_SHOW
    appointment.no_show_marked_at = timezone.now()
    appointment.no_show_marked_by = by
    appointment.save(update_fields=["status", "no_show_marked_at", "no_show_marked_by", "updated_at"])
    return appointment


@transaction.atomic
def complete(appointment: Appointment, *, by) -> Appointment:
    appointment = Appointment.objects.select_for_update().get(pk=appointment.pk)
    if appointment.status != Appointment.STATUS_BOOKED:
        raise AppointmentError("Only a booked appointment can be completed.")
    if appointment.starts_at > timezone.now():
        raise AppointmentError("The appointment has not started yet.")
    appointment.status = Appointment.STATUS_COMPLETED
    appointment.completed_at = timezone.now()
    appointment.completed_by = by
    appointment.save(update_fields=["status", "completed_at", "completed_by", "updated_at"])
    return appointment


def _tell(appointment: Appointment, notification_type: str, *, by, what: str) -> None:
    """Whoever did not make the change hears about it, in-app: the staff member
    when she booked/moved/cancelled, she when the hospital did. A video
    appointment says so -- never its link."""
    when = local_when(appointment.starts_at, appointment.location)
    label = label_for(appointment)
    patient = related_or_none(appointment, "patient")
    if patient is None:
        # She has moved to another hospital (her row is no longer readable
        # here); the sender may still close its own past booking.
        return
    if by is not None and by.pk == patient.user_id:
        notify(
            _staff_user(appointment),
            notification_type=notification_type,
            text=f"{patient.full_name} {what} an appointment ({label}) for {when}.",
            target_kind=Notification.TARGET_APPOINTMENT,
            target_id=appointment.pk,
        )
    else:
        notify(
            recipients.patient_user(patient),
            notification_type=notification_type,
            text=f"Your hospital {what} your appointment ({label}) for {when} at {appointment.location.name}.",
            target_kind=Notification.TARGET_APPOINTMENT,
            target_id=appointment.pk,
        )


# ── Reminders (MC-031) ────────────────────────────────────────────────────────


def _video_on(appointment) -> bool:
    return feature_enabled(TELECONSULT, appointment.organization_id)


def _reminder_context(appointment, user) -> dict:
    # Her own appointment to her own address: the type, the time and the
    # place, nothing clinical. The same P1 outbox rules as alert email apply.
    when = local_when(appointment.starts_at, appointment.location)
    # Phase 19: a video appointment's reminder never carries the link.
    if appointment.mode != MODE_VIDEO:
        where = f"at {appointment.location.name}"
    elif _video_on(appointment):
        where = "by video call. Open the MomCare app at that time to join"
    else:
        where = "by phone. Your clinician will call you at that time"
    return {
        "first_name": getattr(user, "first_name", "") or "patient",
        "appointment_type": TYPE_LABELS[appointment.appointment_type].lower(),
        "when": when,
        "where": where,
        "frontend_url": settings.FRONTEND_URL,
    }


def _reminder_subject(appointment, user=None) -> str:
    # Phase 20: the wording is a template (``common/email_templates.py``,
    # ``appointment_reminder``), overridable with approval; never the link.
    return email_templates.render("appointment_reminder", _reminder_context(appointment, user))[0]


def _reminder_body(appointment, user) -> str:
    return email_templates.render("appointment_reminder", _reminder_context(appointment, user))[1]


def send_appointment_reminders(*, now: datetime | None = None) -> int:
    """Remind her (in-app + email) and the staff member (in-app) once, in the
    24 hours before each booked appointment. Idempotent (``reminder_sent_at``,
    claimed under a row lock); the caller holds ``bypass_rls()``."""
    now = now or timezone.now()
    sent = 0
    # A booking left on an ended episode is never reminded (review batch 31:
    # she was emailed about an antenatal visit after a loss). Ending the
    # episode now cancels them; this covers any booked before that fix.
    due = (
        Appointment.objects.filter(
            Q(pregnancy__isnull=True) | Q(pregnancy__status=Pregnancy.STATUS_ACTIVE),
            status=Appointment.STATUS_BOOKED,
            reminder_sent_at__isnull=True,
            starts_at__gt=now,
            starts_at__lte=now + REMINDER_LEAD,
            # Review batch 45: never a reminder for a doctor who left, a closed
            # branch or a record the hospital closed -- she came in for nobody.
            patient__is_active=True,
            **BOOKABLE_STAFF_AND_BRANCH,
        )
        .exclude(
            # Review batch 65: nor for a woman whose account was closed.
            patient__user__is_active=False
        )
        .values_list("pk", flat=True)
    )
    for pk in list(due):
        try:
            with transaction.atomic():
                appointment = (
                    # of=("self",): an unrelated lock on her patient or hospital row
                    # skipped her reminder.
                    Appointment.objects.select_for_update(skip_locked=True, of=("self",))
                    .filter(pk=pk, reminder_sent_at__isnull=True, status=Appointment.STATUS_BOOKED)
                    .select_related("patient", "location__organization", "staff__user")
                    .first()
                )
                if appointment is None:
                    continue
                # Phase 16: a hospital that switched appointments off sends no
                # reminders (the row stays unclaimed, so switching back on resumes).
                if not feature_enabled("appointments", appointment.organization_id):
                    continue
                appointment.reminder_sent_at = now
                appointment.save(update_fields=["reminder_sent_at", "updated_at"])
                _remind(appointment)
                sent += 1
        except Exception:  # noqa: BLE001 - one appointment must not stop the sweep
            logger.exception("Appointment reminder failed for %s", pk)
    return sent


def _remind(appointment: Appointment) -> None:
    when = local_when(appointment.starts_at, appointment.location)
    label = label_for(appointment)
    if appointment.mode != MODE_VIDEO:
        where = f" at {appointment.location.name}"
    elif _video_on(appointment):
        where = ". Open the app to join"
    else:
        # Teleconsult switched off since she booked: the join link is refused,
        # so the reminder never tells her to use it (review batch 65).
        where = ". Your clinician will call you"
    notify(
        recipients.patient_user(appointment.patient),
        notification_type=Notification.TYPE_APPOINTMENT_REMINDER,
        text=f"Reminder: {label} appointment on {when}{where}.",
        target_kind=Notification.TARGET_APPOINTMENT,
        target_id=appointment.pk,
        channels=(IN_APP, EMAIL),
        email=EmailContent(
            subject=lambda user: _reminder_subject(appointment, user),
            body=lambda user: _reminder_body(appointment, user),
            target_kind=Notification.TARGET_APPOINTMENT,
            target_id=appointment.pk,
            organization_id=appointment.organization_id,
            reason="reminder",
            critical=False,
            audience=EmailOutbox.AUDIENCE_PATIENT,
        ),
    )
    notify(
        _staff_user(appointment),
        notification_type=Notification.TYPE_APPOINTMENT_REMINDER,
        # "Upcoming", not "Tomorrow": the sweep reminds within 24 h, so a
        # same-day booking read as tomorrow (review batch 45).
        text=f"Upcoming: {label} with {appointment.patient.full_name} on {when}.",
        target_kind=Notification.TARGET_APPOINTMENT,
        target_id=appointment.pk,
    )


# ── Joining a video appointment (Phase 19, design C10) ───────────────────────


def join_window(appointment: Appointment) -> tuple[datetime, datetime]:
    return appointment.starts_at - JOIN_OPENS_BEFORE, appointment.ends_at + JOIN_CLOSES_AFTER


def join(appointment: Appointment, *, side: str, now: datetime | None = None) -> video.JoinInfo:
    """Her or her clinician's link, only inside the window and only for a
    booked (or just completed) video appointment. Records the first join of
    each side. The caller has already scoped the appointment to the caller."""
    if appointment.mode != MODE_VIDEO:
        raise JoinRefused("This appointment is in person.", "not_video")
    require_feature(TELECONSULT, appointment.organization_id)
    if appointment.status not in (Appointment.STATUS_BOOKED, Appointment.STATUS_COMPLETED):
        raise JoinRefused("This appointment is not taking place.", "not_joinable", status=appointment.status)
    # A closed record or a closed account takes no call (review batch 65).
    if (
        not Appointment.objects.filter(pk=appointment.pk, patient__is_active=True)
        .exclude(patient__user__is_active=False)
        .exists()
    ):
        raise JoinRefused("This appointment is not taking place.", "not_joinable", status="closed")
    now = now or timezone.now()
    opens, closes = join_window(appointment)
    if not opens <= now <= closes:
        raise JoinRefused(
            "The video link opens 15 minutes before the appointment and closes 30 minutes after it ends.",
            "outside_join_window",
            opens_at=opens.isoformat(),
            closes_at=closes.isoformat(),
        )
    field = "patient_joined_at" if side == "patient" else "staff_joined_at"
    Appointment.objects.filter(pk=appointment.pk, **{f"{field}__isnull": True}).update(**{field: now})
    return video.provider_named(appointment.video_provider).join(appointment.video_room)


# ── Care activity ─────────────────────────────────────────────────────────────


def patients_with_recent_no_show(queryset):
    """``?care_activity=appointment_no_show`` and the dashboard count: a no-show
    marked in the last 30 days, with no appointment booked or completed since."""
    since = timezone.now() - NO_SHOW_FOLLOW_UP_WINDOW
    # Booked since the no-show, or attended since it: an appointment booked in
    # advance and attended after the missed one also takes her off the list.
    rebooked = Appointment.objects.filter(patient=OuterRef("patient")).filter(
        # Only an UPCOMING booking is a rebooking (review batch 45): a later
        # booking she also missed, never marked, took her off the list.
        Q(
            status=Appointment.STATUS_BOOKED,
            created_at__gt=OuterRef("no_show_marked_at"),
            starts_at__gt=timezone.now(),
        )
        | Q(status=Appointment.STATUS_COMPLETED, completed_at__gt=OuterRef("no_show_marked_at"))
    )
    no_show = Appointment.objects.filter(
        patient=OuterRef("pk"), status=Appointment.STATUS_NO_SHOW, no_show_marked_at__gte=since
    ).exclude(Exists(rebooked))
    return queryset.filter(Exists(no_show))
