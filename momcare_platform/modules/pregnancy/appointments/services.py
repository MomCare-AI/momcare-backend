"""Slots, booking, rescheduling, cancelling, no-shows and reminders."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from momcare_platform.core.common.gating import feature_enabled
from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.notifications import recipients
from momcare_platform.core.notifications.channels import EMAIL, IN_APP, EmailContent, notify
from momcare_platform.core.notifications.models import EmailOutbox, Notification
from momcare_platform.modules.pregnancy.appointments.models import TYPE_CHOICES, Appointment, AvailabilitySlot

logger = logging.getLogger(__name__)

# MC-031: one reminder, 24 hours before.
REMINDER_LEAD = timedelta(hours=24)
# How far back a no-show stays a care activity, unless she books again first.
NO_SHOW_FOLLOW_UP_WINDOW = timedelta(days=30)
TYPE_LABELS = dict(TYPE_CHOICES)


class AppointmentError(Exception):
    """A business rule said no (409)."""


def slot_taken_q():
    return Exists(Appointment.objects.filter(slot=OuterRef("pk"), status__in=Appointment.HOLDS_SLOT))


def bookable_slots(queryset):
    """Active, in the future, and not already held by an appointment."""
    return queryset.filter(is_active=True, starts_at__gt=timezone.now()).exclude(slot_taken_q())


def local_when(moment, location) -> str:
    tz = resolve_location_tz(location)
    return timezone.localtime(moment, tz).strftime("%a %d %b %Y, %H:%M")


def _staff_user(appointment_or_slot):
    staff = appointment_or_slot.staff
    user = staff.user if staff is not None else None
    return [user] if user is not None and user.is_active and staff.is_active else []


# ── Slots ─────────────────────────────────────────────────────────────────────


def _overlapping(staff, starts_at, ends_at, *, exclude_pk=None):
    queryset = AvailabilitySlot.objects.filter(
        staff=staff, is_active=True, starts_at__lt=ends_at, ends_at__gt=starts_at
    )
    if exclude_pk is not None:
        queryset = queryset.exclude(pk=exclude_pk)
    return queryset.exists()


@transaction.atomic
def create_slot(*, location, staff, starts_at, ends_at, appointment_type: str, notes: str, by) -> AvailabilitySlot:
    # Lock the staff row so two overlapping slots cannot be created at once.
    type(staff).objects.select_for_update().filter(pk=staff.pk).first()
    if _overlapping(staff, starts_at, ends_at):
        raise AppointmentError("This overlaps another slot of the same staff member.")
    return AvailabilitySlot.objects.create(
        organization_id=location.organization_id,
        location=location,
        staff=staff,
        starts_at=starts_at,
        ends_at=ends_at,
        appointment_type=appointment_type,
        notes=notes,
        created_by=by,
    )


def slot_is_held(slot: AvailabilitySlot) -> bool:
    return slot.appointments.filter(status__in=Appointment.HOLDS_SLOT).exists()


@transaction.atomic
def update_slot(slot: AvailabilitySlot, *, changes: dict) -> AvailabilitySlot:
    slot = AvailabilitySlot.objects.select_for_update().get(pk=slot.pk)
    moving = any(k in changes for k in ("starts_at", "ends_at", "staff", "location"))
    if moving and slot_is_held(slot):
        raise AppointmentError("This slot is booked. Cancel or move the appointment before changing its time.")
    for key, value in changes.items():
        setattr(slot, key, value)
    if slot.ends_at <= slot.starts_at:
        raise AppointmentError("The slot must end after it starts.")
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
        AvailabilitySlot.objects.select_for_update()
        .filter(pk=slot_pk, organization_id=organization_id)
        .select_related("location", "staff__user")
        .first()
    )
    if slot is None:
        raise LookupError("Slot not found.")
    if not slot.is_active or slot.starts_at <= timezone.now():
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


def _create(slot, *, patient, pregnancy, appointment_type, reason, by, rescheduled_from=None) -> Appointment:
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
            )
    except IntegrityError as exc:
        # The partial unique index: another booking won the race.
        raise AppointmentError("This slot has just been booked by someone else. Please choose another.") from exc


@transaction.atomic
def book(*, slot_id, patient, pregnancy, appointment_type: str | None, reason: str, by) -> Appointment:
    slot = _locked_bookable(slot_id, patient.organization_id)
    appointment = _create(
        slot,
        patient=patient,
        pregnancy=pregnancy,
        appointment_type=_resolve_type(slot, appointment_type),
        reason=reason,
        by=by,
    )
    _tell(appointment, Notification.TYPE_APPOINTMENT_BOOKED, by=by, what="booked")
    return appointment


@transaction.atomic
def reschedule(appointment: Appointment, *, slot_id, by, reason: str | None = None) -> Appointment:
    appointment = Appointment.objects.select_for_update().get(pk=appointment.pk)
    if appointment.status != Appointment.STATUS_BOOKED or appointment.starts_at <= timezone.now():
        raise AppointmentError("Only an upcoming booked appointment can be moved.")
    slot = _locked_bookable(slot_id, appointment.organization_id)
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
    )
    _tell(new, Notification.TYPE_APPOINTMENT_RESCHEDULED, by=by, what="moved")
    return new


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
    when she booked/moved/cancelled, she when the hospital did."""
    when = local_when(appointment.starts_at, appointment.location)
    label = TYPE_LABELS[appointment.appointment_type]
    patient = appointment.patient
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


def _reminder_subject(appointment) -> str:
    return "Reminder: your appointment tomorrow"


def _reminder_body(appointment, user) -> str:
    # Her own appointment to her own address: the type, the time and the
    # place, nothing clinical. The same P1 outbox rules as alert email apply.
    when = local_when(appointment.starts_at, appointment.location)
    return (
        f"Dear {user.first_name or 'patient'},\n\n"
        f"This is a reminder of your {TYPE_LABELS[appointment.appointment_type].lower()} appointment on {when} "
        f"at {appointment.location.name}.\n\n"
        "If you cannot come, please cancel or move it in the MomCare app so someone else can use the time.\n\n"
        f"MomCare\n{settings.FRONTEND_URL}"
    )


def send_appointment_reminders(*, now: datetime | None = None) -> int:
    """Remind her (in-app + email) and the staff member (in-app) once, in the
    24 hours before each booked appointment. Idempotent (``reminder_sent_at``,
    claimed under a row lock); the caller holds ``bypass_rls()``."""
    now = now or timezone.now()
    sent = 0
    due = Appointment.objects.filter(
        status=Appointment.STATUS_BOOKED,
        reminder_sent_at__isnull=True,
        starts_at__gt=now,
        starts_at__lte=now + REMINDER_LEAD,
    ).values_list("pk", flat=True)
    for pk in list(due):
        try:
            with transaction.atomic():
                appointment = (
                    Appointment.objects.select_for_update(skip_locked=True)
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
    label = TYPE_LABELS[appointment.appointment_type]
    notify(
        recipients.patient_user(appointment.patient),
        notification_type=Notification.TYPE_APPOINTMENT_REMINDER,
        text=f"Reminder: {label} appointment on {when} at {appointment.location.name}.",
        target_kind=Notification.TARGET_APPOINTMENT,
        target_id=appointment.pk,
        channels=(IN_APP, EMAIL),
        email=EmailContent(
            subject=lambda user: _reminder_subject(appointment),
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
        text=f"Tomorrow: {label} with {appointment.patient.full_name} on {when}.",
        target_kind=Notification.TARGET_APPOINTMENT,
        target_id=appointment.pk,
    )


# ── Care activity ─────────────────────────────────────────────────────────────


def patients_with_recent_no_show(queryset):
    """``?care_activity=appointment_no_show`` and the dashboard count: a no-show
    marked in the last 30 days, with no appointment booked or completed since."""
    since = timezone.now() - NO_SHOW_FOLLOW_UP_WINDOW
    rebooked = Appointment.objects.filter(
        patient=OuterRef("patient"),
        status__in=(Appointment.STATUS_BOOKED, Appointment.STATUS_COMPLETED),
        created_at__gt=OuterRef("no_show_marked_at"),
    )
    no_show = Appointment.objects.filter(
        patient=OuterRef("pk"), status=Appointment.STATUS_NO_SHOW, no_show_marked_at__gte=since
    ).exclude(Exists(rebooked))
    return queryset.filter(Exists(no_show))
