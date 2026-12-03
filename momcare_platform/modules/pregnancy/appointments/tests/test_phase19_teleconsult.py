"""Teleconsult appointments (Phase 19, design C10): video slots, her
per-booking acknowledgement of the video terms, the provider interface (a
random Jitsi room by default, no link with ``none``), and the link served only
by the two join endpoints inside the window -- never in a list, an email or a
notification."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from django.core import mail
from django.test import override_settings
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.organization.models import AuditLog
from momcare_platform.modules.pregnancy.appointments import services
from momcare_platform.modules.pregnancy.appointments.models import Appointment, AvailabilitySlot
from momcare_platform.modules.pregnancy.visits.tests.test_phase16_feature_gates import switch_off

pytestmark = pytest.mark.django_db

SLOTS = "/api/availability-slots/"
MINE = "/api/my-appointments/"
TERMS = {"video_terms_acknowledged": True}


def post(client, url, auth, body=None):
    return client.post(url, data=body or {}, content_type="application/json", **auth)


def video_slot(clinic, *, minutes_from_now: int = 10, staff=None, mode: str = "video"):
    start = timezone.now() + timedelta(minutes=minutes_from_now)
    return AvailabilitySlot.objects.create(
        organization=clinic.a.org,
        location=clinic.location,
        staff=staff or clinic.provider.staff,
        starts_at=start,
        ends_at=start + timedelta(minutes=20),
        mode=mode,
        created_by=clinic.provider,
    )


def book(client, clinic, slot, **body):
    return post(client, MINE, clinic.mother_auth, {"slot": str(slot.pk), "appointment_type": "review", **body})


def test_a_clinician_creates_a_video_slot_unless_teleconsult_is_off(client, clinic):
    start = (timezone.now() + timedelta(days=1)).replace(microsecond=0)
    body = {
        "location": str(clinic.location.pk),
        "starts_at": start.isoformat(),
        "ends_at": (start + timedelta(minutes=20)).isoformat(),
        "mode": "video",
    }
    created = post(client, SLOTS, clinic.provider_auth, body)
    assert created.status_code == 201, created.content
    assert created.json()["mode"] == "video"
    offered = client.get(f"{MINE}available-slots/?mode=video", **clinic.mother_auth).json()
    assert [s["mode"] for s in offered["results"]] == ["video"]

    switch_off(clinic.a.org, "teleconsult")
    later = {
        **body,
        "starts_at": (start + timedelta(hours=2)).isoformat(),
        "ends_at": (start + timedelta(hours=3)).isoformat(),
    }
    refused = post(client, SLOTS, clinic.provider_auth, later)
    assert refused.status_code == 403 and refused.json()["feature"] == "teleconsult"
    # Her app is no longer offered a video slot; in-person booking is untouched.
    assert client.get(f"{MINE}available-slots/", **clinic.mother_auth).json()["count"] == 0


def test_booking_a_video_slot_needs_her_acknowledgement_and_lists_never_carry_the_link(client, clinic):
    slot = video_slot(clinic, minutes_from_now=60 * 26)
    refused = book(client, clinic, slot)
    assert refused.status_code == 400 and refused.json()["code"] == "video_terms_required"
    assert not Appointment.objects.exists()

    response = book(client, clinic, slot, **TERMS)
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["mode"] == "video" and body["join_window"]["opens_at"]
    appointment = Appointment.objects.get()
    # A random 128-bit room: 32 hex characters, no name, id or date in it.
    assert re.fullmatch(r"[0-9a-f]{32}", appointment.video_room)
    assert appointment.video_provider == "jitsi" and appointment.video_terms_version == "2026-12-03"
    assert appointment.video_terms_acknowledged_by_id == clinic.patient.user_id
    for text in (
        str(client.get(MINE, **clinic.mother_auth).json()),
        str(client.get(f"{MINE}{appointment.pk}/", **clinic.mother_auth).json()),
        str(client.get("/api/appointments/", **clinic.provider_auth).json()),
        str(list(Notification.objects.values_list("message", flat=True))),
    ):
        assert appointment.video_room not in text and "meet.jit.si" not in text
    assert (
        post(client, MINE, clinic.mother_auth, {"slot": str(slot.pk), "video_terms_version": "1999"}).status_code
        == 400
    )


def test_the_link_opens_only_inside_its_window_for_her_and_her_own_clinician(client, clinic):
    soon = video_slot(clinic, minutes_from_now=10)
    later = video_slot(clinic, minutes_from_now=120)
    book(client, clinic, soon, **TERMS)
    book(client, clinic, later, **TERMS)
    now_appt = Appointment.objects.get(slot=soon)
    later_appt = Appointment.objects.get(slot=later)

    early = client.get(f"{MINE}{later_appt.pk}/join/", **clinic.mother_auth)
    assert early.status_code == 409 and early.json()["code"] == "outside_join_window"
    assert early.json()["opens_at"] and early.json()["closes_at"]

    joined = client.get(f"{MINE}{now_appt.pk}/join/", **clinic.mother_auth)
    assert joined.status_code == 200, joined.content
    data = joined.json()
    assert data["join_url"] == f"https://meet.jit.si/{now_appt.video_room}"
    assert data["demo_service"] is True and "third party" in data["limits"] and data["recording"] is False
    now_appt.refresh_from_db()
    assert now_appt.patient_joined_at is not None
    assert AuditLog.objects.filter(resource="appointment-video-link", resource_id=str(now_appt.pk)).exists()

    staff = client.get(f"/api/appointments/{now_appt.pk}/join/", **clinic.provider_auth)
    assert staff.status_code == 200 and staff.json()["join_url"] == data["join_url"]
    other_staff = client.get(f"/api/appointments/{now_appt.pk}/join/", **clinic.nurse_auth)
    assert other_staff.status_code == 403 and other_staff.json()["code"] == "not_your_call"
    assert client.get(f"/api/appointments/{now_appt.pk}/join/", **clinic.other_provider_auth).status_code == 404
    assert client.get(f"{MINE}{now_appt.pk}/join/", **clinic.neighbour_auth).status_code == 404

    # Long after the end: closed again.
    Appointment.objects.filter(pk=now_appt.pk).update(
        starts_at=timezone.now() - timedelta(hours=2), ends_at=timezone.now() - timedelta(minutes=31)
    )
    assert client.get(f"{MINE}{now_appt.pk}/join/", **clinic.mother_auth).json()["code"] == "outside_join_window"


def test_not_joinable_when_cancelled_or_in_person(client, clinic):
    slot = video_slot(clinic, minutes_from_now=5)
    book(client, clinic, slot, **TERMS)
    appointment = Appointment.objects.get()
    post(client, f"{MINE}{appointment.pk}/cancel/", clinic.mother_auth)
    assert client.get(f"{MINE}{appointment.pk}/join/", **clinic.mother_auth).json()["code"] == "not_joinable"
    in_person = video_slot(clinic, minutes_from_now=8, staff=clinic.nurse.staff, mode="in_person")
    book(client, clinic, in_person)
    other = Appointment.objects.get(slot=in_person)
    assert other.mode == "in_person" and other.video_room == ""
    assert client.get(f"{MINE}{other.pk}/join/", **clinic.mother_auth).json()["code"] == "not_video"


@override_settings(MOMCARE_VIDEO_PROVIDER="none")
def test_with_no_video_provider_she_is_told_her_clinician_will_phone(client, clinic):
    slot = video_slot(clinic, minutes_from_now=5)
    book(client, clinic, slot, **TERMS)
    appointment = Appointment.objects.get()
    assert appointment.video_provider == "none" and appointment.video_room == ""
    data = client.get(f"{MINE}{appointment.pk}/join/", **clinic.mother_auth).json()
    assert data["join_url"] is None and "call you" in data["instructions"] and data["provider"] == "none"


def test_staff_booking_confirms_the_terms_and_a_reschedule_carries_them_with_a_new_room(client, clinic):
    first = video_slot(clinic, minutes_from_now=60 * 30)
    refused = post(
        client,
        "/api/appointments/",
        clinic.provider_auth,
        {"slot": str(first.pk), "patient": str(clinic.patient.pk), "appointment_type": "review"},
    )
    assert refused.status_code == 400 and refused.json()["code"] == "video_terms_required"
    made = post(
        client,
        "/api/appointments/",
        clinic.provider_auth,
        {"slot": str(first.pk), "patient": str(clinic.patient.pk), "appointment_type": "review", **TERMS},
    )
    assert made.status_code == 201, made.content
    original = Appointment.objects.get()
    assert original.video_terms_acknowledged_by_id == clinic.provider.pk
    moved_to = video_slot(clinic, minutes_from_now=60 * 50)
    moved = post(client, f"{MINE}{original.pk}/reschedule/", clinic.mother_auth, {"slot": str(moved_to.pk)})
    assert moved.status_code == 201, moved.content
    new = Appointment.objects.get(slot=moved_to)
    assert new.mode == "video" and new.video_room != original.video_room
    assert new.video_terms_acknowledged_at == original.video_terms_acknowledged_at


def test_a_video_reminder_says_open_the_app_and_never_carries_the_link(clinic):
    slot = video_slot(clinic, minutes_from_now=60 * 20)
    services.book(
        slot_id=slot.pk,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        appointment_type="review",
        reason="",
        by=clinic.patient.user,
        video_terms={"acknowledged": True},
    )
    appointment = Appointment.objects.get()
    with bypass_rls():
        assert services.send_appointment_reminders() == 1
    texts = list(
        Notification.objects.filter(notification_type="appointment_reminder").values_list("message", flat=True)
    )
    assert any("video call" in t and "Open the app to join" in t for t in texts)
    for message in mail.outbox:
        assert "Open the MomCare app at that time to join" in message.body
        assert appointment.video_room not in message.body and "jit.si" not in message.body
    assert all(appointment.video_room not in t for t in texts)


def test_the_join_window_service_rule(clinic):
    slot = video_slot(clinic, minutes_from_now=60)
    appointment = services.book(
        slot_id=slot.pk,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        appointment_type="review",
        reason="",
        by=clinic.patient.user,
        video_terms={"acknowledged": True},
    )
    opens, closes = services.join_window(appointment)
    assert opens == appointment.starts_at - timedelta(minutes=15)
    assert closes == appointment.ends_at + timedelta(minutes=30)
    with pytest.raises(services.JoinRefused):
        services.join(appointment, side="patient", now=opens - timedelta(seconds=1))
    assert services.join(appointment, side="patient", now=opens).join_url
    assert services.join(appointment, side="staff", now=closes).join_url
    with pytest.raises(services.JoinRefused):
        services.join(appointment, side="staff", now=closes + timedelta(seconds=1))
