"""Weekly availability (``POST /api/availability-slots/bulk/``): many slots at
once through the single create's rules, wall-clock times in the location's
zone, past and overlapping slots skipped and counted, preview saves nothing."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import PASSWORD as NGO_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import make_ngo
from momcare_platform.modules.pregnancy.appointments.models import Appointment, AvailabilitySlot
from momcare_platform.modules.pregnancy.visits.tests.test_phase16_feature_gates import switch_off

pytestmark = pytest.mark.django_db

BULK = "/api/availability-slots/bulk/"
MINE = "/api/my-appointments/"
KARACHI = ZoneInfo("Asia/Karachi")
UTC = ZoneInfo("UTC")


def post(client, url, auth, body):
    return client.post(url, data=body, content_type="application/json", **auth)


def set_zone(clinic, name: str) -> ZoneInfo:
    clinic.location.timezone = name
    clinic.location.save(update_fields=["timezone", "updated_at"])
    return ZoneInfo(name)


def next_monday(tz) -> date:
    today = timezone.localtime(timezone.now(), tz).date()
    return today + timedelta(days=7 - today.weekday())


def body(clinic, **overrides):
    monday = next_monday(KARACHI)
    return {
        "location": str(clinic.location.pk),
        "staff": str(clinic.provider.staff.pk),
        "days_of_week": [0, 1, 2, 3, 4],
        "start_time": "09:00",
        "end_time": "10:00",
        "slot_minutes": 20,
        "from_date": monday.isoformat(),
        "to_date": (monday + timedelta(days=6)).isoformat(),
        **overrides,
    }


def test_a_working_week_of_slots_in_the_locations_zone(client, clinic):
    set_zone(clinic, "Asia/Karachi")
    response = post(client, BULK, clinic.admin_auth, body(clinic))
    assert response.status_code == 201, response.content
    data = response.json()
    # Mon-Fri x three 20-minute slots between 09:00 and 10:00.
    assert data == {**data, "created": 15, "skipped_existing": 0, "skipped_past": 0, "total_requested": 15}
    assert len(data["first"]) == 15
    slots = list(AvailabilitySlot.objects.filter(staff=clinic.provider.staff).order_by("starts_at"))
    assert len(slots) == 15
    monday = next_monday(KARACHI)
    # 09:00 in Karachi (UTC+5) is 04:00 UTC.
    assert slots[0].starts_at == datetime(monday.year, monday.month, monday.day, 4, 0, tzinfo=UTC)
    assert slots[0].ends_at - slots[0].starts_at == timedelta(minutes=20)
    assert {timezone.localtime(s.starts_at, KARACHI).strftime("%H:%M") for s in slots} == {"09:00", "09:20", "09:40"}
    assert {timezone.localtime(s.starts_at, KARACHI).weekday() for s in slots} == {0, 1, 2, 3, 4}
    assert all(s.organization_id == clinic.a.org.pk and s.created_by_id == clinic.a.admin.pk for s in slots)
    assert all(s.mode == "in_person" and s.appointment_type == "" for s in slots)


def test_a_last_slot_that_does_not_fit_is_dropped(client, clinic):
    set_zone(clinic, "Asia/Karachi")
    response = post(client, BULK, clinic.admin_auth, body(clinic, days_of_week=[0], end_time="10:10", slot_minutes=30))
    # 09:00 and 09:30 fit; 10:00-10:30 would end after 10:10.
    assert response.status_code == 201 and response.json()["created"] == 2


def test_overlapping_existing_slots_are_skipped_not_refused(client, clinic):
    set_zone(clinic, "Asia/Karachi")
    monday = next_monday(KARACHI)
    at = datetime(monday.year, monday.month, monday.day, 9, 10, tzinfo=KARACHI)
    AvailabilitySlot.objects.create(
        organization=clinic.a.org,
        location=clinic.location,
        staff=clinic.provider.staff,
        starts_at=at,
        ends_at=at + timedelta(minutes=20),
        created_by=clinic.a.admin,
    )
    # A withdrawn slot blocks nothing (the single create's rule: active slots only).
    gone = at + timedelta(days=1)
    AvailabilitySlot.objects.create(
        organization=clinic.a.org,
        location=clinic.location,
        staff=clinic.provider.staff,
        starts_at=gone,
        ends_at=gone + timedelta(minutes=20),
        created_by=clinic.a.admin,
        is_active=False,
    )
    response = post(client, BULK, clinic.admin_auth, body(clinic))
    assert response.status_code == 201, response.content
    data = response.json()
    # 09:10-09:30 overlaps the 09:00 and the 09:20 slot of Monday.
    assert (data["created"], data["skipped_existing"], data["total_requested"]) == (13, 2, 15)
    # Running the same week again creates nothing new.
    again = post(client, BULK, clinic.admin_auth, body(clinic)).json()
    assert (again["created"], again["skipped_existing"]) == (0, 15)
    assert AvailabilitySlot.objects.filter(staff=clinic.provider.staff, is_active=True).count() == 14


def _zone_at_midday() -> ZoneInfo:
    now = timezone.now()
    for hours in range(-11, 13):
        name = "Etc/GMT" if hours == 0 else f"Etc/GMT{-hours:+d}"  # Etc/GMT-5 is UTC+5
        if 10 <= now.astimezone(ZoneInfo(name)).hour <= 14:
            return ZoneInfo(name)
    raise AssertionError("no zone at midday")


def test_slots_already_past_today_are_skipped(client, clinic):
    tz = _zone_at_midday()
    set_zone(clinic, str(tz))
    today = timezone.localtime(timezone.now(), tz).date()
    starts = [datetime.combine(today, datetime.min.time(), tzinfo=tz) + timedelta(minutes=10 * i) for i in range(143)]
    before = sum(1 for s in starts if s <= timezone.now())
    response = post(
        client,
        BULK,
        clinic.admin_auth,
        body(
            clinic,
            days_of_week=[today.weekday()],
            start_time="00:00",
            end_time="23:50",
            slot_minutes=10,
            from_date=today.isoformat(),
            to_date=today.isoformat(),
        ),
    )
    after = sum(1 for s in starts if s <= timezone.now())
    assert response.status_code == 201, response.content
    data = response.json()
    assert data["total_requested"] == 143
    assert before <= data["skipped_past"] <= after and data["skipped_past"] > 0
    assert data["created"] == 143 - data["skipped_past"]
    created = AvailabilitySlot.objects.filter(staff=clinic.provider.staff)
    assert created.count() == data["created"]
    assert not created.filter(starts_at__lte=timezone.now() - timedelta(minutes=1)).exists()


def test_a_day_the_clocks_go_forward(client, clinic):
    """Europe/London, last Sunday of March: 01:00-02:00 never happens."""
    tz = set_zone(clinic, "Europe/London")
    year = timezone.now().year + 1
    sunday = date(year, 3, 31) - timedelta(days=(date(year, 3, 31).weekday() + 1) % 7)
    response = post(
        client,
        BULK,
        clinic.admin_auth,
        body(
            clinic,
            days_of_week=[6],
            start_time="00:00",
            end_time="04:00",
            slot_minutes=60,
            from_date=sunday.isoformat(),
            to_date=sunday.isoformat(),
        ),
    )
    assert response.status_code == 201, response.content
    assert response.json()["created"] == 3
    starts = [s.starts_at for s in AvailabilitySlot.objects.filter(staff=clinic.provider.staff).order_by("starts_at")]
    # 00:00 GMT, then 02:00 and 03:00 BST: back to back in real time, no overlap.
    assert [timezone.localtime(s, tz).strftime("%H:%M") for s in starts] == ["00:00", "02:00", "03:00"]
    assert starts == [datetime(sunday.year, sunday.month, sunday.day, h, tzinfo=UTC) for h in (0, 1, 2)]


def test_preview_creates_nothing(client, clinic):
    set_zone(clinic, "Asia/Karachi")
    response = post(client, BULK, clinic.admin_auth, body(clinic, slot_minutes=10, end_time="13:00", preview=True))
    assert response.status_code == 200, response.content
    data = response.json()
    assert data["created"] == 5 * 24 and data["total_requested"] == 120
    assert len(data["first"]) == 20
    assert data["first"][0]["starts_at"].startswith(next_monday(KARACHI).isoformat() + "T04:00:00")
    assert not AvailabilitySlot.objects.exists()


def test_who_may_open_weekly_slots(client, clinic, auth):
    request = body(clinic)
    # Her app, an NGO and another hospital: refused.
    assert post(client, BULK, clinic.mother_auth, request).status_code == 403
    ngo = make_ngo()
    assert post(client, BULK, auth(ngo.admin.email, NGO_PASSWORD), request).status_code == 403
    # Another hospital: our clinician and our branch are not theirs (the single
    # create's 400 on the field, which says nothing of whether the id exists).
    other_staff = post(client, BULK, clinic.other_auth, request)
    assert other_staff.status_code == 400 and "staff" in other_staff.json()
    mine_elsewhere = post(client, BULK, clinic.other_auth, {**request, "staff": str(clinic.other_provider.staff.pk)})
    assert mine_elsewhere.status_code == 400 and "location" in mine_elsewhere.json()
    # A nurse may not open a doctor's time; a clinician opens their own.
    assert post(client, BULK, clinic.nurse_auth, request).status_code == 403
    own = {k: v for k, v in request.items() if k != "staff"}
    assert post(client, BULK, clinic.provider_auth, own).status_code == 201
    assert not AvailabilitySlot.objects.exclude(staff=clinic.provider.staff).exists()


def test_field_errors_and_the_caps(client, clinic):
    set_zone(clinic, "Asia/Karachi")
    monday = next_monday(KARACHI)
    cases: list[tuple[dict, str]] = [
        ({"to_date": (monday + timedelta(days=57)).isoformat()}, "to_date"),
        ({"days_of_week": []}, "days_of_week"),
        ({"days_of_week": [7]}, "days_of_week"),
        ({"end_time": "09:00"}, "end_time"),
        ({"start_time": "9am"}, "start_time"),
        ({"slot_minutes": 5}, "slot_minutes"),
        ({"slot_minutes": 121}, "slot_minutes"),
        ({"from_date": (monday - timedelta(days=14)).isoformat()}, "from_date"),
        ({"to_date": (monday - timedelta(days=1)).isoformat()}, "to_date"),
        ({"mode": "phone"}, "mode"),
        ({"appointment_type": "massage"}, "appointment_type"),
    ]
    for change, field in cases:
        response = post(client, BULK, clinic.admin_auth, body(clinic, **change))
        assert response.status_code == 400 and field in response.json(), (change, response.content)
    # 56 days is allowed.
    assert (
        post(
            client,
            BULK,
            clinic.admin_auth,
            body(clinic, days_of_week=[0], to_date=(monday + timedelta(days=56)).isoformat(), preview=True),
        ).status_code
        == 200
    )
    # 4 days x 143 ten-minute slots = 572 > 500.
    many = post(
        client,
        BULK,
        clinic.admin_auth,
        body(clinic, days_of_week=[0, 1, 2, 3], start_time="00:00", end_time="23:50", slot_minutes=10),
    )
    assert many.status_code == 400 and many.json()["code"] == "too_many_slots"
    assert many.json()["total_requested"] == 572
    assert not AvailabilitySlot.objects.exists()


def test_the_query_count_does_not_grow_with_the_slots(client, clinic):
    set_zone(clinic, "Asia/Karachi")
    # Warm the per-hospital caches (organization status, feature switches) first.
    assert post(client, BULK, clinic.admin_auth, body(clinic, preview=True)).status_code == 200
    with CaptureQueriesContext(connection) as one_day:
        assert post(client, BULK, clinic.admin_auth, body(clinic, days_of_week=[0])).status_code == 201
    AvailabilitySlot.objects.all().delete()
    with CaptureQueriesContext(connection) as five_days:
        response = post(client, BULK, clinic.admin_auth, body(clinic, slot_minutes=10, end_time="12:00"))
        assert response.status_code == 201 and response.json()["created"] == 90
    assert len(five_days) == len(one_day)


def test_she_sees_the_new_slots_and_books_one(client, clinic):
    set_zone(clinic, "Asia/Karachi")
    monday = next_monday(KARACHI)
    assert post(client, BULK, clinic.admin_auth, body(clinic, appointment_type="anc_visit")).status_code == 201
    window = f"?from={monday.isoformat()}&to={(monday + timedelta(days=6)).isoformat()}&mode=in_person&type=anc_visit"
    listed = client.get(f"{MINE}available-slots/{window}&page_size=100", **clinic.mother_auth)
    assert listed.status_code == 200 and listed.json()["count"] == 15
    first = listed.json()["results"][0]
    assert first["staff_id"] == str(clinic.provider.staff.pk)
    booked = post(client, MINE, clinic.mother_auth, {"slot": first["id"], "reason": "Check-up"})
    assert booked.status_code == 201, booked.content
    assert Appointment.objects.get(pk=booked.json()["id"]).slot_id is not None
    # The booked one leaves the list.
    assert client.get(f"{MINE}available-slots/{window}", **clinic.mother_auth).json()["count"] == 14


def test_video_slots_follow_the_teleconsult_switch(client, clinic):
    set_zone(clinic, "Asia/Karachi")
    created = post(client, BULK, clinic.provider_auth, body(clinic, mode="video", days_of_week=[0]))
    assert created.status_code == 201, created.content
    assert set(AvailabilitySlot.objects.values_list("mode", flat=True)) == {"video"}
    monday = next_monday(KARACHI)
    offered = client.get(
        f"{MINE}available-slots/?from={monday.isoformat()}&to={monday.isoformat()}&mode=video", **clinic.mother_auth
    ).json()
    assert offered["count"] == 3

    switch_off(clinic.a.org, "teleconsult")
    refused = post(client, BULK, clinic.provider_auth, body(clinic, mode="video", days_of_week=[1]))
    assert refused.status_code == 403 and refused.json()["feature"] == "teleconsult"
    preview = post(client, BULK, clinic.provider_auth, body(clinic, mode="video", days_of_week=[1], preview=True))
    assert preview.status_code == 403
    assert AvailabilitySlot.objects.count() == 3
    # In person is untouched.
    assert post(client, BULK, clinic.provider_auth, body(clinic, days_of_week=[1])).status_code == 201


def test_appointments_switched_off_refuses_the_weekly_create(client, clinic):
    switch_off(clinic.a.org, "appointments")
    response = post(client, BULK, clinic.admin_auth, body(clinic))
    assert response.status_code == 403 and response.json()["feature"] == "appointments"
