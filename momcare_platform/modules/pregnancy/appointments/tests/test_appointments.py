"""Availability slots and appointments (Phase 8, MC-029...031, MC-045)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.notifications.models import EmailOutbox, Notification
from momcare_platform.modules.pregnancy.appointments import services
from momcare_platform.modules.pregnancy.appointments.models import Appointment, AvailabilitySlot

SLOTS = "/api/availability-slots/"
APPTS = "/api/appointments/"
MINE = "/api/my-appointments/"


def iso(moment):
    return moment.isoformat()


def post(client, url, auth, body=None):
    return client.post(url, data=body or {}, content_type="application/json", **auth)


@pytest.fixture
def slot_times():
    start = (timezone.now() + timedelta(days=2)).replace(minute=0, second=0, microsecond=0)
    return start, start + timedelta(minutes=30)


@pytest.fixture
def slot(client, clinic, slot_times):
    start, end = slot_times
    response = post(
        client,
        SLOTS,
        clinic.admin_auth,
        {
            "location": str(clinic.location.pk),
            "staff": str(clinic.provider.staff.pk),
            "starts_at": iso(start),
            "ends_at": iso(end),
            "appointment_type": "anc_visit",
        },
    )
    assert response.status_code == 201, response.content
    return response.json()


def make_slot(clinic, start, *, staff=None):
    return AvailabilitySlot.objects.create(
        organization=clinic.a.org,
        location=clinic.location,
        staff=staff or clinic.provider.staff,
        starts_at=start,
        ends_at=start + timedelta(minutes=30),
        created_by=clinic.a.admin,
    )


def test_slots_who_may_create_and_the_rules(client, clinic, slot_times):
    start, end = slot_times
    base = {"location": str(clinic.location.pk), "starts_at": iso(start), "ends_at": iso(end)}
    # A clinician adds their own availability (staff defaults to themselves)...
    own = post(client, SLOTS, clinic.provider_auth, base)
    assert own.status_code == 201 and own.json()["staff_id"] == str(clinic.provider.staff.pk)
    # ...but not someone else's.
    assert post(client, SLOTS, clinic.nurse_auth, {**base, "staff": str(clinic.provider.staff.pk)}).status_code == 403
    # Overlap with the same person's slot.
    assert post(client, SLOTS, clinic.admin_auth, {**base, "staff": str(clinic.provider.staff.pk)}).status_code == 409
    # Past, inverted, too long, foreign location / staff.
    past = {
        **base,
        "starts_at": iso(start - timedelta(days=5)),
        "ends_at": iso(start - timedelta(days=5, minutes=-30)),
    }
    assert post(client, SLOTS, clinic.provider_auth, past).status_code == 400
    assert post(client, SLOTS, clinic.provider_auth, {**base, "ends_at": iso(start)}).status_code == 400
    long = {**base, "starts_at": iso(start + timedelta(days=1)), "ends_at": iso(start + timedelta(days=1, hours=13))}
    assert post(client, SLOTS, clinic.provider_auth, long).status_code == 400
    foreign = {**base, "location": str(clinic.other_patient.location.pk)}
    assert post(client, SLOTS, clinic.provider_auth, foreign).status_code == 400
    assert (
        post(client, SLOTS, clinic.admin_auth, {**base, "staff": str(clinic.other_provider.staff.pk)}).status_code
        == 400
    )
    assert post(client, SLOTS, clinic.mother_auth, base).status_code == 403


def test_slot_detail_update_withdraw_and_tenancy(client, clinic, slot):
    url = f"{SLOTS}{slot['id']}/"
    assert client.get(url, **clinic.nurse_auth).json()["is_booked"] is False
    assert client.get(url, **clinic.other_auth).status_code == 404
    patched = client.patch(
        url, data={"notes": "Bring your ANC card"}, content_type="application/json", **clinic.admin_auth
    )
    assert patched.status_code == 200 and patched.json()["notes"] == "Bring your ANC card"
    # A nurse cannot change the provider's slot.
    assert (
        client.patch(url, data={"notes": "x"}, content_type="application/json", **clinic.nurse_auth).status_code == 403
    )
    assert client.delete(url, **clinic.other_auth).status_code == 404
    assert client.delete(url, **clinic.provider_auth).status_code == 204
    assert AvailabilitySlot.objects.get(pk=slot["id"]).is_active is False


def test_she_books_a_listed_slot_and_nobody_can_book_it_twice(client, clinic, slot):
    listed = client.get(f"{MINE}available-slots/", **clinic.mother_auth).json()
    assert [s["id"] for s in listed["results"]] == [slot["id"]]
    booked = post(client, MINE, clinic.mother_auth, {"slot": slot["id"], "reason": "Routine check"})
    assert booked.status_code == 201, booked.content
    body = booked.json()
    assert body["status"] == "booked" and body["appointment_type"] == "anc_visit"
    assert "staff_notes" not in body and "mrn" not in body
    # The provider hears she booked.
    assert Notification.objects.filter(recipient=clinic.provider, notification_type="appointment_booked").exists()

    again = post(client, MINE, clinic.neighbour_auth, {"slot": slot["id"]})
    assert again.status_code == 409
    assert client.get(f"{MINE}available-slots/", **clinic.neighbour_auth).json()["count"] == 0
    # A booked slot cannot be withdrawn or moved.
    assert client.delete(f"{SLOTS}{slot['id']}/", **clinic.admin_auth).status_code == 409
    moved = client.patch(
        f"{SLOTS}{slot['id']}/",
        data={"starts_at": iso(timezone.now() + timedelta(days=9))},
        content_type="application/json",
        **clinic.admin_auth,
    )
    assert moved.status_code == 409
    # A slot of the wrong type for the request.
    assert (
        post(client, MINE, clinic.neighbour_auth, {"slot": slot["id"], "appointment_type": "lab"}).status_code == 409
    )


def test_she_sees_whose_slot_it_is_and_can_ask_for_one_doctor(client, clinic, slot_times):
    # 11 Dec 2026, asked for by the app: choose a doctor for this appointment.
    by_provider = make_slot(clinic, slot_times[0])
    by_nurse = make_slot(clinic, slot_times[1], staff=clinic.nurse.staff)
    url = f"{MINE}available-slots/"
    listed = {s["id"]: s for s in client.get(url, **clinic.mother_auth).json()["results"]}
    assert listed[str(by_provider.pk)]["staff_id"] == str(clinic.provider.staff.pk)
    assert listed[str(by_nurse.pk)]["staff_id"] == str(clinic.nurse.staff.pk)
    assert "notes" not in listed[str(by_provider.pk)] and "created_by" not in listed[str(by_provider.pk)]

    only = client.get(url, {"staff": str(clinic.nurse.staff.pk)}, **clinic.mother_auth).json()
    assert [s["id"] for s in only["results"]] == [str(by_nurse.pk)]
    # Another hospital's clinician, an unknown id or a bad one: nothing, never a 500.
    other = client.get(url, {"staff": str(clinic.other_provider.staff.pk)}, **clinic.mother_auth).json()
    assert other["count"] == 0
    assert client.get(url, {"staff": "not-a-uuid"}, **clinic.mother_auth).json()["count"] == 0


def test_the_database_holds_one_live_appointment_per_slot(clinic, slot_times):
    """Fault-injection target: the partial unique index, independent of the
    row lock in ``services.book``."""
    slot = make_slot(clinic, slot_times[0])
    common = dict(
        organization=clinic.a.org,
        slot=slot,
        location=clinic.location,
        staff=clinic.provider.staff,
        appointment_type="review",
        starts_at=slot.starts_at,
        ends_at=slot.ends_at,
    )
    Appointment.objects.create(patient=clinic.patient, booked_by=clinic.patient.user, **common)
    with pytest.raises(IntegrityError), transaction.atomic():
        Appointment.objects.create(patient=clinic.neighbour, booked_by=clinic.neighbour.user, **common)
    # A cancelled one does not hold the slot.
    Appointment.objects.filter(slot=slot).update(status="cancelled")
    Appointment.objects.create(patient=clinic.neighbour, booked_by=clinic.neighbour.user, **common)


def test_other_hospitals_slots_and_appointments_are_404(client, clinic, slot):
    assert client.get(f"{MINE}available-slots/", **clinic.other_mother_auth).json()["count"] == 0
    assert post(client, MINE, clinic.other_mother_auth, {"slot": slot["id"]}).status_code == 404
    appointment = post(client, MINE, clinic.mother_auth, {"slot": slot["id"]}).json()
    for auth in (clinic.other_auth, clinic.other_provider_auth):
        assert client.get(f"{APPTS}{appointment['id']}/", **auth).status_code == 404
        assert post(client, f"{APPTS}{appointment['id']}/cancel/", auth).status_code == 404
    assert client.get(f"{MINE}{appointment['id']}/", **clinic.neighbour_auth).status_code == 404
    assert post(client, f"{MINE}{appointment['id']}/cancel/", clinic.neighbour_auth).status_code == 404
    assert client.get(APPTS, **clinic.mother_auth).status_code == 403


def test_reschedule_frees_the_old_slot_and_keeps_the_history(client, clinic, slot):
    appointment = post(client, MINE, clinic.mother_auth, {"slot": slot["id"]}).json()
    later = make_slot(clinic, timezone.now() + timedelta(days=4))
    moved = post(client, f"{MINE}{appointment['id']}/reschedule/", clinic.mother_auth, {"slot": str(later.pk)})
    assert moved.status_code == 201, moved.content
    assert moved.json()["rescheduled_from_id"] == appointment["id"]
    assert Appointment.objects.get(pk=appointment["id"]).status == "rescheduled"
    # The first slot is bookable again.
    assert post(client, MINE, clinic.neighbour_auth, {"slot": slot["id"]}).status_code == 201
    # A moved appointment cannot be moved again.
    assert (
        post(client, f"{MINE}{appointment['id']}/reschedule/", clinic.mother_auth, {"slot": slot["id"]}).status_code
        == 409
    )


def test_cancel_and_staff_calendar(client, clinic, slot, slot_times):
    appointment = post(client, MINE, clinic.mother_auth, {"slot": slot["id"]}).json()
    day = timezone.localtime(slot_times[0]).date()
    calendar = client.get(f"{APPTS}?from={day}&to={day}&staff={clinic.provider.staff.pk}", **clinic.nurse_auth).json()
    assert [a["id"] for a in calendar["results"]] == [appointment["id"]]
    assert calendar["results"][0]["patient_name"]
    assert client.get(f"{APPTS}?from={day}&to={day}", **clinic.other_auth).json()["count"] == 0
    assert client.get(f"{APPTS}?assigned_to=me&from={day}&to={day}", **clinic.provider_auth).json()["count"] == 1
    assert client.get(f"{APPTS}?from=2026-01-01&to=2026-12-31", **clinic.nurse_auth).status_code == 400

    cancelled = post(client, f"{MINE}{appointment['id']}/cancel/", clinic.mother_auth, {"reason": "Travelling"})
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert post(client, f"{MINE}{appointment['id']}/cancel/", clinic.mother_auth).status_code == 409
    assert client.get(f"{SLOTS}{slot['id']}/", **clinic.nurse_auth).json()["is_booked"] is False


def test_staff_book_for_her_and_she_hears_about_it(client, clinic, slot):
    booked = post(client, APPTS, clinic.nurse_auth, {"slot": slot["id"], "patient": str(clinic.patient.pk)})
    assert booked.status_code == 201, booked.content
    assert Notification.objects.filter(recipient=clinic.patient.user, notification_type="appointment_booked").exists()
    other = post(client, APPTS, clinic.nurse_auth, {"slot": slot["id"], "patient": str(clinic.other_patient.pk)})
    assert other.status_code == 404


def test_today_no_show_and_the_care_activity(client, clinic):
    start = timezone.now() - timedelta(minutes=45)
    past_slot = make_slot(clinic, start)
    appointment = Appointment.objects.create(
        organization=clinic.a.org,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        slot=past_slot,
        location=clinic.location,
        staff=clinic.provider.staff,
        appointment_type="anc_visit",
        starts_at=past_slot.starts_at,
        ends_at=past_slot.ends_at,
        booked_by=clinic.patient.user,
    )
    future = make_slot(clinic, timezone.now() + timedelta(days=3))
    future_appt = post(client, MINE, clinic.neighbour_auth, {"slot": str(future.pk), "appointment_type": "lab"}).json()
    assert post(client, f"{APPTS}{future_appt['id']}/no-show/", clinic.nurse_auth).status_code == 409

    today = client.get(f"{APPTS}today/", **clinic.nurse_auth).json()
    if timezone.localtime(start, timezone.get_fixed_timezone(0)).date() == timezone.now().date():
        assert str(appointment.pk) in [a["id"] for a in today["results"]]

    marked = post(client, f"{APPTS}{appointment.pk}/no-show/", clinic.nurse_auth)
    assert marked.status_code == 200 and marked.json()["status"] == "no_show"
    listed = client.get("/api/patients/?care_activity=appointment_no_show", **clinic.nurse_auth).json()
    assert [p["id"] for p in listed["results"]] == [str(clinic.patient.pk)]
    assert (
        client.get("/api/patients/dashboard-kpis/", **clinic.nurse_auth).json()["care_activities"][
            "appointment_no_show"
        ]
        == 1
    )
    # Booking again takes her off the list.
    again = make_slot(clinic, timezone.now() + timedelta(days=5))
    post(client, MINE, clinic.mother_auth, {"slot": str(again.pk), "appointment_type": "review"})
    assert client.get("/api/patients/?care_activity=appointment_no_show", **clinic.nurse_auth).json()["count"] == 0


def test_complete_through_patch_and_staff_notes_stay_off_her_screen(client, clinic):
    past_slot = make_slot(clinic, timezone.now() - timedelta(minutes=10))
    appointment = Appointment.objects.create(
        organization=clinic.a.org,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        slot=past_slot,
        location=clinic.location,
        staff=clinic.provider.staff,
        appointment_type="ultrasound",
        starts_at=past_slot.starts_at,
        ends_at=past_slot.ends_at,
        booked_by=clinic.patient.user,
    )
    url = f"{APPTS}{appointment.pk}/"
    response = client.patch(
        url,
        data={"status": "completed", "staff_notes": "Growth normal"},
        content_type="application/json",
        **clinic.provider_auth,
    )
    assert response.status_code == 200 and response.json()["status"] == "completed"
    mine = client.get(f"{MINE}{appointment.pk}/", **clinic.mother_auth).json()
    assert mine["status"] == "completed" and "staff_notes" not in mine
    assert (
        client.patch(
            url, data={"status": "booked"}, content_type="application/json", **clinic.provider_auth
        ).status_code
        == 400
    )


def test_reminders_once_24_hours_before_in_app_and_through_the_outbox(client, clinic, settings):
    settings.MOMCARE_ALERT_EMAILS_ENABLED = True
    soon = make_slot(clinic, timezone.now() + timedelta(hours=20))
    later = make_slot(clinic, timezone.now() + timedelta(hours=40))
    for slot in (soon, later):
        post(client, MINE, clinic.mother_auth, {"slot": str(slot.pk), "appointment_type": "anc_visit"})
    with bypass_rls():
        assert services.send_appointment_reminders() == 1
        assert services.send_appointment_reminders() == 0
    assert (
        Notification.objects.filter(recipient=clinic.patient.user, notification_type="appointment_reminder").count()
        == 1
    )
    assert (
        Notification.objects.filter(recipient=clinic.provider, notification_type="appointment_reminder").count() == 1
    )
    with bypass_rls():
        row = EmailOutbox.objects.get(audience="patient")
    assert row.recipient_user_id == clinic.patient.user.pk
    assert row.target_kind == "appointment"


@pytest.mark.parametrize("closed", ["doctor", "account", "branch"])
def test_a_slot_of_a_deactivated_doctor_or_a_closed_branch_is_neither_listed_nor_bookable(client, clinic, closed):
    """Before, the open slots of a doctor who left (or of a closed branch) stayed
    bookable from her app and nobody was there to see her."""
    slot = make_slot(clinic, timezone.now() + timedelta(days=3))
    with bypass_rls():
        if closed == "doctor":
            type(clinic.provider.staff).objects.filter(pk=clinic.provider.staff.pk).update(is_active=False)
        elif closed == "account":
            type(clinic.provider).objects.filter(pk=clinic.provider.pk).update(is_active=False)
        else:
            type(clinic.location).objects.filter(pk=clinic.location.pk).update(is_active=False)

    listed = client.get(f"{MINE}available-slots/", **clinic.mother_auth).json()
    assert str(slot.pk) not in [row["id"] for row in listed["results"]]
    booked = post(client, MINE, clinic.mother_auth, {"slot": str(slot.pk)})
    assert booked.status_code == 409, booked.content
    assert not Appointment.objects.filter(slot=slot).exists()


def test_rescheduling_needs_her_open_pregnancy_like_booking(client, clinic, slot):
    from momcare_platform.core.patients.models import Pregnancy

    appointment = post(client, MINE, clinic.mother_auth, {"slot": slot["id"]}).json()
    later = make_slot(clinic, timezone.now() + timedelta(days=4))
    with bypass_rls():
        Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(status=Pregnancy.STATUS_DELIVERED)

    moved = post(client, f"{MINE}{appointment['id']}/reschedule/", clinic.mother_auth, {"slot": str(later.pk)})

    assert moved.status_code == 403 and moved.json()["code"] == "enrolment_required"
    assert not Appointment.objects.filter(slot=later).exists()


def test_a_slot_patch_keeps_the_12_hour_limit(client, clinic, slot, slot_times):
    start, _end = slot_times
    response = client.patch(
        f"{SLOTS}{slot['id']}/",
        data={"ends_at": iso(start + timedelta(days=30))},
        content_type="application/json",
        **clinic.admin_auth,
    )
    assert response.status_code in (400, 409), response.content
    assert AvailabilitySlot.objects.get(pk=slot["id"]).ends_at - AvailabilitySlot.objects.get(
        pk=slot["id"]
    ).starts_at == timedelta(minutes=30)


@pytest.mark.parametrize(
    "query", ["?from=9999-12-31", "?from=9999-12-31&to=9999-12-31", "?from=0001-01-01&to=0001-01-01"]
)
def test_calendar_dates_at_the_edges_are_a_400_not_a_500(client, clinic, query):
    assert client.get(f"{APPTS}{query}", **clinic.admin_auth).status_code == 400
    assert client.get(f"{SLOTS}{query}", **clinic.admin_auth).status_code == 400


def _past_booking(clinic, start):
    past_slot = make_slot(clinic, start)
    return Appointment.objects.create(
        organization=clinic.a.org,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        slot=past_slot,
        location=clinic.location,
        staff=clinic.provider.staff,
        appointment_type="anc_visit",
        starts_at=past_slot.starts_at,
        ends_at=past_slot.ends_at,
        booked_by=clinic.patient.user,
    )


def test_attending_an_earlier_booked_appointment_takes_her_off_the_no_show_list(client, clinic):
    """12 Dec review: an appointment booked BEFORE the no-show and attended
    after it left her on the list for 30 days."""
    missed = _past_booking(clinic, timezone.now() - timedelta(days=2))
    attended = _past_booking(clinic, timezone.now() - timedelta(hours=2))
    assert post(client, f"{APPTS}{missed.pk}/no-show/", clinic.nurse_auth).status_code == 200
    listed = client.get("/api/patients/?care_activity=appointment_no_show", **clinic.nurse_auth).json()
    assert listed["count"] == 1
    done = client.patch(
        f"{APPTS}{attended.pk}/", data={"status": "completed"}, content_type="application/json", **clinic.provider_auth
    )
    assert done.status_code == 200, done.content
    assert client.get("/api/patients/?care_activity=appointment_no_show", **clinic.nurse_auth).json()["count"] == 0


def test_the_no_show_list_follows_the_appointments_switch(client, clinic):
    from momcare_platform.modules.pregnancy.visits.tests.test_phase16_feature_gates import switch_off  # noqa: PLC0415

    missed = _past_booking(clinic, timezone.now() - timedelta(days=2))
    post(client, f"{APPTS}{missed.pk}/no-show/", clinic.nurse_auth)
    switch_off(clinic.a.org, "appointments")
    listed = client.get("/api/patients/?care_activity=appointment_no_show", **clinic.nurse_auth)
    assert listed.status_code == 403 and listed.json()["code"] == "feature_disabled"
    kpis = client.get("/api/patients/dashboard-kpis/", **clinic.nurse_auth).json()
    assert kpis["care_activities"]["appointment_no_show"] is None


def test_a_refused_completion_keeps_none_of_the_patch(client, clinic, slot):
    booked = post(client, APPTS, clinic.nurse_auth, {"slot": slot["id"], "patient": str(clinic.patient.pk)})
    assert booked.status_code == 201, booked.content
    response = client.patch(
        f"{APPTS}{booked.json()['id']}/",
        data={"status": "completed", "staff_notes": "Seen and well."},
        content_type="application/json",
        **clinic.provider_auth,
    )
    assert response.status_code == 409
    assert Appointment.objects.get(pk=booked.json()["id"]).staff_notes == ""


def test_a_slot_is_at_most_two_years_ahead(client, clinic):
    start = timezone.now().replace(year=9999, month=12, day=31, hour=22, minute=0, second=0, microsecond=0)
    response = post(
        client,
        SLOTS,
        clinic.admin_auth,
        {
            "location": str(clinic.location.pk),
            "staff": str(clinic.provider.staff.pk),
            "starts_at": iso(start),
            "ends_at": iso(start + timedelta(minutes=30)),
        },
    )
    assert response.status_code == 400 and "starts_at" in response.json()


# ── Review batch 45 ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("closed", ["doctor", "account", "branch", "patient"])
def test_no_reminder_for_a_doctor_who_left_a_closed_branch_or_a_closed_record(client, clinic, closed):
    """Her booking stayed live and was reminded: she came in for nobody."""
    soon = make_slot(clinic, timezone.now() + timedelta(hours=20))
    booked = post(client, MINE, clinic.mother_auth, {"slot": str(soon.pk), "appointment_type": "anc_visit"})
    assert booked.status_code == 201, booked.content
    with bypass_rls():
        if closed == "doctor":
            type(clinic.provider.staff).objects.filter(pk=clinic.provider.staff.pk).update(is_active=False)
        elif closed == "account":
            type(clinic.provider).objects.filter(pk=clinic.provider.pk).update(is_active=False)
        elif closed == "branch":
            type(clinic.location).objects.filter(pk=clinic.location.pk).update(is_active=False)
        else:
            type(clinic.patient).objects.filter(pk=clinic.patient.pk).update(is_active=False)
        assert services.send_appointment_reminders() == 0


def test_the_staff_reminder_does_not_say_tomorrow_for_a_same_day_booking(client, clinic):
    soon = make_slot(clinic, timezone.now() + timedelta(hours=3))
    booked = post(client, MINE, clinic.mother_auth, {"slot": str(soon.pk), "appointment_type": "anc_visit"})
    assert booked.status_code == 201, booked.content
    with bypass_rls():
        assert services.send_appointment_reminders() == 1
    text = Notification.objects.get(recipient=clinic.provider, notification_type="appointment_reminder").message
    assert not text.startswith("Tomorrow")


def test_a_doctor_with_upcoming_bookings_is_not_deactivated(client, clinic):
    from momcare_platform.core.staff import services as staff_services  # noqa: PLC0415

    later = make_slot(clinic, timezone.now() + timedelta(days=3), staff=clinic.nurse.staff)
    booked = post(client, MINE, clinic.mother_auth, {"slot": str(later.pk), "appointment_type": "anc_visit"})
    assert booked.status_code == 201, booked.content
    with pytest.raises(staff_services.StaffError, match="appointment"):
        staff_services.deactivate_staff(clinic.nurse.staff)
    clinic.nurse.staff.refresh_from_db()
    assert clinic.nurse.staff.is_active


def test_staff_cannot_move_a_booking_of_a_closed_record(client, clinic, slot):
    appointment = post(client, MINE, clinic.mother_auth, {"slot": slot["id"]}).json()
    with bypass_rls():
        type(clinic.patient).objects.filter(pk=clinic.patient.pk).update(is_active=False)
    later = make_slot(clinic, timezone.now() + timedelta(days=4))
    moved = post(client, f"{APPTS}{appointment['id']}/reschedule/", clinic.nurse_auth, {"slot": str(later.pk)})
    assert moved.status_code in (400, 404, 409), moved.content
    assert not Appointment.objects.filter(slot=later).exists()


def test_a_later_booking_she_also_missed_does_not_take_her_off_the_no_show_list(client, clinic):
    missed = _past_booking(clinic, timezone.now() - timedelta(days=3))
    assert post(client, f"{APPTS}{missed.pk}/no-show/", clinic.nurse_auth).status_code == 200
    _past_booking(clinic, timezone.now() - timedelta(hours=3))  # booked after, missed, never marked
    listed = client.get("/api/patients/?care_activity=appointment_no_show", **clinic.nurse_auth).json()
    assert listed["count"] == 1


def test_a_slot_time_without_its_time_zone_is_refused(client, clinic):
    start = (timezone.now() + timedelta(days=2)).replace(minute=0, second=0, microsecond=0, tzinfo=None)
    response = post(
        client,
        SLOTS,
        clinic.admin_auth,
        {
            "location": str(clinic.location.pk),
            "staff": str(clinic.provider.staff.pk),
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(minutes=30)).isoformat(),
        },
    )
    assert response.status_code == 400 and "starts_at" in response.json().get("errors", response.json()), (
        response.content
    )
