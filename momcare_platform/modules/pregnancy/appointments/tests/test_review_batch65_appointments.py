"""Review batch 65: appointments.

* Her move to another clinician tells the clinician she left.
* Closing her record or her account cancels her booked visits (the slot was
  held, the video link served, her clinician reminded); a closed record or
  account takes no call and no reminder.
* With teleconsult switched off, a video reminder never says to open the app.
"""

from __future__ import annotations

import pytest
from django.core import mail

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.patients.services import deactivate_patient
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.appointments import services
from momcare_platform.modules.pregnancy.appointments.models import Appointment
from momcare_platform.modules.pregnancy.appointments.tests.test_phase19_teleconsult import (
    MINE,
    TERMS,
    book,
    post,
    video_slot,
)
from momcare_platform.modules.pregnancy.privacy import closure
from momcare_platform.modules.pregnancy.visits.tests.test_phase16_feature_gates import switch_off

pytestmark = pytest.mark.django_db


def _book_soon(client, clinic, minutes=10):
    slot = video_slot(clinic, minutes_from_now=minutes)
    assert book(client, clinic, slot, **TERMS).status_code == 201
    return Appointment.objects.get(slot=slot)


def test_moving_to_another_clinician_tells_the_one_she_left(client, clinic):
    first = video_slot(clinic, minutes_from_now=48 * 60, mode="in_person")
    other = video_slot(clinic, minutes_from_now=72 * 60, mode="in_person", staff=clinic.nurse.staff)
    booked = book(client, clinic, first).json()
    moved = post(client, f"{MINE}{booked['id']}/reschedule/", clinic.mother_auth, {"slot": str(other.pk)})
    assert moved.status_code in (200, 201), moved.content
    told = Notification.objects.filter(recipient=clinic.provider, notification_type="appointment_cancelled")
    assert told.count() == 1 and "another clinician" in told.get().message


def test_closing_her_record_cancels_her_booked_visits(client, clinic):
    appointment = _book_soon(client, clinic)
    deactivate_patient(clinic.patient, reason="Left the area.")
    appointment.refresh_from_db()
    assert appointment.status == Appointment.STATUS_CANCELLED


def test_a_closed_record_takes_no_call(client, clinic):
    appointment = _book_soon(client, clinic)
    Patient.objects.filter(pk=clinic.patient.pk).update(is_active=False)
    with pytest.raises(services.JoinRefused):
        services.join(Appointment.objects.get(pk=appointment.pk), side="staff")


def test_closing_her_account_cancels_her_booked_visits(client, clinic):
    appointment = _book_soon(client, clinic, minutes=60 * 20)
    request = closure.request_closure(clinic.patient.user)
    closure.complete_closure(request.pk, by=clinic.a.admin)
    appointment.refresh_from_db()
    assert appointment.status == Appointment.STATUS_CANCELLED


def test_a_closed_account_gets_no_reminder(client, clinic):
    _book_soon(client, clinic, minutes=60 * 20)
    User.objects.filter(pk=clinic.patient.user_id).update(is_active=False)
    with bypass_rls():
        assert services.send_appointment_reminders() == 0


def test_a_video_reminder_with_teleconsult_off_says_she_will_be_called(client, clinic):
    _book_soon(client, clinic, minutes=60 * 20)
    switch_off(clinic.a.org, "teleconsult")
    mail.outbox.clear()
    with bypass_rls():
        assert services.send_appointment_reminders() == 1
    texts = list(
        Notification.objects.filter(notification_type="appointment_reminder").values_list("message", flat=True)
    )
    assert not any("Open the app" in t for t in texts)
    assert any("Your clinician will call you" in t for t in texts)
    assert all("Open the MomCare app" not in m.body for m in mail.outbox)
