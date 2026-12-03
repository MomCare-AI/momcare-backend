"""The WHO eight-contact schedule's window rule (Phase 17, design C1): a table
test over every contact boundary, pure (no database)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from momcare_platform.modules.pregnancy.visits import schedule
from momcare_platform.modules.pregnancy.visits.schedule import (
    DONE,
    DUE,
    MISSED,
    NOT_APPLICABLE,
    OVERDUE,
    UNKNOWN,
    UPCOMING,
)

TODAY = date(2026, 12, 3)


def edd_for(ga_days: int) -> date:
    """The EDD that puts her at ``ga_days`` of gestation today."""
    return TODAY + timedelta(days=280 - ga_days)


def statuses(ga_days: int, *, visits=(), booked_days_ago: int = 400, **kwargs) -> dict[int, str]:
    rows = schedule.contact_statuses(
        edd=edd_for(ga_days),
        today=TODAY,
        visits=list(visits),
        booked_on=TODAY - timedelta(days=booked_days_ago),
        **kwargs,
    )
    return {row["number"]: row["status"] for row in rows}


def wk(weeks: int, days: int = 0) -> int:
    return weeks * 7 + days


# (contact, GA as weeks+days, expected) -- every boundary of every window.
BOUNDARIES = [
    # Contact 1 (<= 12 weeks): due from conception to 12+6, overdue 13+0..19+6, missed at 20+0.
    (1, wk(0), DUE),
    (1, wk(12, 6), DUE),
    (1, wk(13), OVERDUE),
    (1, wk(19, 6), OVERDUE),
    (1, wk(20), MISSED),
    # Contact 2 (20 weeks): due 13+0..21+6, overdue 22+0..25+6, missed at 26+0.
    (2, wk(12, 6), UPCOMING),
    (2, wk(13), DUE),
    (2, wk(21, 6), DUE),
    (2, wk(22), OVERDUE),
    (2, wk(25, 6), OVERDUE),
    (2, wk(26), MISSED),
    # Contact 3 (26 weeks): due 21+0..27+6, overdue 28+0..29+6, missed at 30+0.
    (3, wk(20, 6), UPCOMING),
    (3, wk(21), DUE),
    (3, wk(27, 6), DUE),
    (3, wk(28), OVERDUE),
    (3, wk(29, 6), OVERDUE),
    (3, wk(30), MISSED),
    # Contact 4 (30 weeks): due 27+0..31+6, overdue 32+0..33+6, missed at 34+0.
    (4, wk(26, 6), UPCOMING),
    (4, wk(27), DUE),
    (4, wk(31, 6), DUE),
    (4, wk(32), OVERDUE),
    (4, wk(33, 6), OVERDUE),
    (4, wk(34), MISSED),
    # Contact 5 (34 weeks): due 31+0..35+6; no overdue (36 is two weeks later): missed at 36+0.
    (5, wk(30, 6), UPCOMING),
    (5, wk(31), DUE),
    (5, wk(35, 6), DUE),
    (5, wk(36), MISSED),
    # Contact 6 (36 weeks): due 35+0..37+6, missed at 38+0.
    (6, wk(34, 6), UPCOMING),
    (6, wk(35), DUE),
    (6, wk(37, 6), DUE),
    (6, wk(38), MISSED),
    # Contact 7 (38 weeks): due 37+0..39+6, missed at 40+0.
    (7, wk(36, 6), UPCOMING),
    (7, wk(37), DUE),
    (7, wk(39, 6), DUE),
    (7, wk(40), MISSED),
    # Contact 8 (40 weeks): due 39+0..41+6, then overdue until the pregnancy ends (never "missed").
    (8, wk(38, 6), UPCOMING),
    (8, wk(39), DUE),
    (8, wk(41, 6), DUE),
    (8, wk(42), OVERDUE),
    (8, wk(44), OVERDUE),
]


@pytest.mark.parametrize(("contact", "ga_days", "expected"), BOUNDARIES)
def test_every_contact_boundary(contact, ga_days, expected):
    assert statuses(ga_days)[contact] == expected


def test_windows_are_the_who_target_weeks():
    assert [w.target_week for w in schedule.WINDOWS] == [12, 20, 26, 30, 34, 36, 38, 40]
    # The overdue window is empty exactly where the next target is two weeks away.
    assert [w.overdue_days is None for w in schedule.WINDOWS] == [False] * 4 + [True] * 3 + [False]


def visit(number: int, on: date, **extra) -> schedule.VisitFact:
    return schedule.VisitFact(id=f"v{number}", contact_number=number, visited_on=on, **extra)


def test_a_visit_holding_a_contact_makes_it_done_whatever_the_date():
    got = statuses(wk(29), visits=[visit(3, TODAY - timedelta(days=20))])
    assert got[3] == DONE
    # Seen for contact 3, so 1 and 2 (never held) are missed, not overdue.
    assert got[1] == MISSED and got[2] == MISSED
    assert got[4] == DUE


def test_a_later_contact_done_turns_an_open_earlier_one_into_missed():
    # At 21+3 contact 2 would still be due; she was seen for contact 3 instead.
    got = statuses(wk(21, 3), visits=[visit(3, TODAY)])
    assert got[2] == MISSED and got[3] == DONE
    # ...but only once its window has opened: a contact not yet due stays upcoming.
    assert got[4] == UPCOMING


def test_a_window_closed_before_her_first_contact_here_is_missed_before_booking():
    # Booked at 14+0 (today): contact 1 closed at 12+6 -- missed, not overdue.
    rows = schedule.contact_statuses(edd=edd_for(wk(14)), today=TODAY, visits=[], booked_on=TODAY)
    first = rows[0]
    assert first["status"] == MISSED and first["before_booking"] is True
    assert rows[1]["status"] == DUE and rows[1]["before_booking"] is False
    # Booked at 12+6 (a week ago) and not seen since: overdue, the hospital's to follow up.
    rows = schedule.contact_statuses(
        edd=edd_for(wk(13, 6)), today=TODAY, visits=[], booked_on=TODAY - timedelta(days=7)
    )
    assert rows[0]["status"] == OVERDUE and rows[0]["before_booking"] is False


def test_an_ended_pregnancy_freezes_on_its_outcome_day():
    # Delivered at 38+0, a week ago: contact 7 was due then -> not applicable;
    # contact 5 was missed before the birth -> stays missed; contact 8 not applicable.
    rows = schedule.contact_statuses(
        edd=edd_for(wk(39)),
        today=TODAY,
        visits=[visit(6, TODAY - timedelta(days=14))],
        booked_on=TODAY - timedelta(days=200),
        ended_on=TODAY - timedelta(days=7),
        is_active=False,
    )
    got = {row["number"]: row["status"] for row in rows}
    assert got[5] == MISSED and got[6] == DONE
    assert got[7] == NOT_APPLICABLE and got[8] == NOT_APPLICABLE


def test_no_edd_means_unknown_never_a_guess():
    rows = schedule.contact_statuses(edd=None, today=TODAY, visits=[visit(2, TODAY)], booked_on=TODAY)
    got = {row["number"]: row["status"] for row in rows}
    assert got[2] == DONE
    assert {n: s for n, s in got.items() if n != 2} == dict.fromkeys([1, 3, 4, 5, 6, 7, 8], UNKNOWN)
    assert rows[0]["target_date"] is None and rows[0]["window"]["due_from"] is None


def test_window_dates_name_the_first_and_last_day():
    rows = schedule.contact_statuses(edd=edd_for(wk(10)), today=TODAY, visits=[], booked_on=TODAY)
    start = edd_for(wk(10)) - timedelta(days=280)
    third = rows[2]
    assert third["target_date"] == start + timedelta(weeks=26)
    assert third["window"]["due_from"] == start + timedelta(days=wk(21))
    assert third["window"]["due_until"] == start + timedelta(days=wk(27, 6))
    assert third["window"]["overdue_until"] == start + timedelta(days=wk(29, 6))
    assert third["window"]["missed_from"] == start + timedelta(days=wk(30))
    assert rows[4]["window"]["overdue_until"] is None  # contact 5: no overdue window
    assert rows[7]["window"]["missed_from"] is None  # contact 8: never missed


def test_next_contact_is_the_earliest_open_one():
    rows = schedule.contact_statuses(
        edd=edd_for(wk(23)),
        today=TODAY,
        visits=[visit(1, TODAY - timedelta(weeks=12))],
        booked_on=TODAY - timedelta(weeks=12),
    )
    nxt = schedule.next_contact(rows)
    assert nxt is not None and nxt["number"] == 2 and nxt["status"] == OVERDUE
    her = schedule.her_next_contact(rows)
    assert her is not None and "overdue" in her["message"]["en"] and her["message"]["ur"]


def test_checklist_items_each_name_a_who_recommendation():
    for item in schedule.CHECKLIST:
        assert item.recommendation and item.recommendation[0] in "ABCE"
        assert item.timing_basis in ("who", "ours")
    codes = [item.code for item in schedule.CHECKLIST]
    assert len(codes) == len(set(codes))
    # "every contact" items appear on all eight; "at booking" items only on her first.
    rows = schedule.contact_statuses(edd=edd_for(wk(16)), today=TODAY, visits=[visit(2, TODAY)], booked_on=TODAY)
    body = schedule.staff_schedule(rows)
    assert body["booking_contact"] == 2
    by_number = {c["number"]: {i["code"] for i in c["checklist"]} for c in body["contacts"]}
    assert all("tobacco_enquiry" in codes for codes in by_number.values())
    assert "hb_test" in by_number[2] and not any("hb_test" in by_number[n] for n in by_number if n != 2)
    assert "ultrasound_before_24_weeks" in by_number[1] and "ultrasound_before_24_weeks" in by_number[2]
    assert "glucose_screen" in by_number[3]
