"""Review batch 31: ending her episode cancels the visits she had booked on it.

Failed before the fix: ``end_episode`` never touched her appointments, so a
booking after a miscarriage stayed live, held the clinician's slot, and the
reminder sweep emailed her "Reminder: Antenatal visit" the day before.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.notifications.models import EmailOutbox
from momcare_platform.modules.pregnancy.appointments import services as appointments
from momcare_platform.modules.pregnancy.appointments.models import Appointment, AvailabilitySlot
from momcare_platform.modules.pregnancy.delivery.services import end_episode

pytestmark = pytest.mark.django_db


def _book(clinic, hours_ahead: float) -> Appointment:
    start = timezone.now() + timedelta(hours=hours_ahead)
    slot = AvailabilitySlot.objects.create(
        organization=clinic.a.org,
        location=clinic.location,
        staff=clinic.provider.staff,
        starts_at=start,
        ends_at=start + timedelta(minutes=30),
        created_by=clinic.a.admin,
    )
    return appointments.book(
        slot_id=slot.pk,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        appointment_type="anc_visit",
        reason="",
        by=clinic.a.admin,
    )


def test_ending_her_episode_cancels_her_future_bookings_and_their_reminders(clinic):
    booked = _book(clinic, 30)
    end_episode(clinic.pregnancy, status="miscarriage", reason="pregnancy_loss", by=clinic.a.admin)

    booked.refresh_from_db()
    assert booked.status == Appointment.STATUS_CANCELLED
    assert booked.cancelled_by is None and booked.cancel_reason
    emails_before = EmailOutbox.objects.count()
    assert appointments.send_appointment_reminders(now=booked.starts_at - timedelta(hours=23)) == 0
    assert EmailOutbox.objects.count() == emails_before


def test_the_reminder_sweep_skips_a_booking_on_an_ended_episode(clinic):
    """The backstop: a booking left on an ended episode (made before this fix)
    is never reminded."""
    booked = _book(clinic, 30)
    type(clinic.pregnancy).objects.filter(pk=clinic.pregnancy.pk).update(status="miscarriage")
    assert appointments.send_appointment_reminders(now=booked.starts_at - timedelta(hours=23)) == 0
    booked.refresh_from_db()
    assert booked.reminder_sent_at is None


def test_a_booking_on_an_open_episode_is_still_reminded(clinic):
    booked = _book(clinic, 30)
    assert appointments.send_appointment_reminders(now=booked.starts_at - timedelta(hours=23)) == 1
