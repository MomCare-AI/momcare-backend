"""The WHO postnatal contacts (Phase 18, design C3) -- pure, table-tested.

WHO recommendations on maternal and newborn care for a positive postnatal
experience (Geneva: WHO, 2022): at least four postnatal care contacts for the
woman and her newborn -- the first within 24 hours of the birth, the second
between 48 and 72 hours, the third between days 7 and 14, the fourth during
week 6. The windows are WHO's; **the status rule around them is ours**
(builder's call, labelled in every payload), the same shape as the antenatal
schedule's (Phase 17):

- ``done``: a postnatal visit holds the contact (its ``contact_number``);
- ``upcoming``: before its window;
- ``due``: inside its window;
- ``overdue``: after its window, until the next contact's window opens (the
  fourth: until the episode ends);
- ``missed``: once the next window has opened, or a later contact was done;
- ``not_applicable``: the episode ended before it was held.

Time is measured from the recorded birth (``delivered_at``) in hours; a day is
24 hours after the birth (the day of the birth is day 0). Not reviewed by an
obstetrician.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

DONE = "done"
UPCOMING = "upcoming"
DUE = "due"
OVERDUE = "overdue"
MISSED = "missed"
NOT_APPLICABLE = "not_applicable"
STATUSES = (DONE, UPCOMING, DUE, OVERDUE, MISSED, NOT_APPLICABLE)


@dataclass(frozen=True)
class PncContact:
    number: int
    label: str
    # Window in hours after the birth, half-open [start, end).
    start_hours: int
    end_hours: int


CONTACTS: tuple[PncContact, ...] = (
    PncContact(1, "Within 24 hours of the birth", 0, 24),
    PncContact(2, "48 to 72 hours after the birth", 48, 72),
    PncContact(3, "Days 7 to 14 after the birth", 7 * 24, 15 * 24),
    # "During week 6": days 35 to 42 after the birth (both ends kept, so the
    # common reading "at six weeks" -- day 42 -- falls inside).
    PncContact(4, "Week 6 after the birth", 35 * 24, 43 * 24),
)
CONTACT_COUNT = len(CONTACTS)
BY_NUMBER = {c.number: c for c in CONTACTS}

RULE = (
    "Windows from WHO 2022 (within 24 h, 48-72 h, days 7-14, week 6 = days 35-42). Our rule, not WHO's: due "
    "inside the window, overdue after it until the next window opens (the fourth until discharge), missed once "
    "the next window opens or a later contact is done."
)
SOURCE = (
    "WHO recommendations on maternal and newborn care for a positive postnatal experience. Geneva: WHO, 2022 "
    "(at least four postnatal contacts). Licence CC BY-NC-SA 3.0 IGO: cited, our own wording."
)


def next_window_start(number: int) -> int | None:
    following = BY_NUMBER.get(number + 1)
    return following.start_hours if following else None


def hours_since(delivered_at: datetime, moment: datetime) -> float:
    return (moment - delivered_at).total_seconds() / 3600


def default_contact_number(delivered_at: datetime | None, visited_at: datetime) -> int | None:
    """A visit is the latest contact whose window has opened by then -- a visit
    on day 4 is a late second contact, not an early third (postnatal visits are
    rarely early; builder's call). The clinician may change it. None without a
    birth."""
    if delivered_at is None:
        return None
    hours = hours_since(delivered_at, visited_at)
    number = 1
    for contact in CONTACTS:
        if hours >= contact.start_hours:
            number = contact.number
    return number


def status_of(contact: PncContact, *, hours: float, done: bool, later_done: bool, ended: bool) -> str:
    if done:
        return DONE
    if hours < contact.start_hours:
        status = UPCOMING
    elif hours < contact.end_hours:
        status = MISSED if later_done else DUE
    else:
        following = next_window_start(contact.number)
        status = MISSED if later_done or (following is not None and hours >= following) else OVERDUE
    if ended and status in (UPCOMING, DUE, OVERDUE):
        return NOT_APPLICABLE
    return status


def contact_statuses(
    *, delivered_at: datetime | None, now: datetime, held: dict[int, list], ended_at: datetime | None = None
) -> list[dict]:
    """One row per WHO postnatal contact. ``held``: {contact number: visits
    holding it}. ``ended_at``: the discharge (statuses are taken then, and
    anything still open becomes ``not_applicable``)."""
    if delivered_at is None:
        return []
    as_of = min(now, ended_at) if ended_at else now
    hours = hours_since(delivered_at, as_of)
    highest_done = max((n for n, visits in held.items() if visits), default=0)
    rows = []
    for contact in CONTACTS:
        visits = held.get(contact.number) or []
        following = next_window_start(contact.number)
        rows.append(
            {
                "number": contact.number,
                "label": contact.label,
                "window": {
                    "opens_at": delivered_at + timedelta(hours=contact.start_hours),
                    "closes_at": delivered_at + timedelta(hours=contact.end_hours),
                    "missed_from": delivered_at + timedelta(hours=following) if following is not None else None,
                },
                "status": status_of(
                    contact,
                    hours=hours,
                    done=bool(visits),
                    later_done=highest_done > contact.number,
                    ended=ended_at is not None,
                ),
                "visits": visits,
            }
        )
    return rows


def next_contact(rows: list[dict]) -> dict | None:
    for wanted in ((OVERDUE, DUE), (UPCOMING,)):
        for row in rows:
            if row["status"] in wanted:
                return row
    return None


def counts(rows: list[dict]) -> dict[str, int]:
    tally = dict.fromkeys(STATUSES, 0)
    for row in rows:
        tally[row["status"]] += 1
    return tally


# ── Her app's wording (English + Urdu; our own unreviewed translation) ───────

HER_LABELS = {
    DONE: {"en": "Done", "ur": "ہو گیا"},
    UPCOMING: {"en": "Coming up", "ur": "آنے والا"},
    DUE: {"en": "Due now", "ur": "اب ہونا ہے"},
    OVERDUE: {"en": "Overdue", "ur": "تاخیر ہو گئی"},
    MISSED: {"en": "Missed", "ur": "رہ گیا"},
    NOT_APPLICABLE: {"en": "No longer needed", "ur": "اب ضرورت نہیں"},
}
HER_CONTACT_LABELS = {
    1: {"en": "Check-up in the first day after the birth", "ur": "پیدائش کے پہلے دن کا معائنہ"},
    2: {"en": "Check-up 2 to 3 days after the birth", "ur": "پیدائش کے 2 سے 3 دن بعد کا معائنہ"},
    3: {"en": "Check-up 1 to 2 weeks after the birth", "ur": "پیدائش کے 1 سے 2 ہفتے بعد کا معائنہ"},
    4: {"en": "Check-up 6 weeks after the birth", "ur": "پیدائش کے 6 ہفتے بعد کا معائنہ"},
}


def her_contact(row: dict) -> dict:
    return {
        "number": row["number"],
        "label": HER_CONTACT_LABELS[row["number"]],
        "from": row["window"]["opens_at"],
        "until": row["window"]["closes_at"],
        "status": row["status"],
        "status_label": HER_LABELS[row["status"]],
    }


def her_next_contact(rows: list[dict], tz=None) -> dict | None:
    """``tz``: her branch's zone. The window opens at a UTC instant (the birth
    plus N hours); printed as a UTC date, a birth between midnight and 5 am in
    Pakistan read a day early (review batch 51)."""
    row = next_contact(rows)
    if row is None:
        return None
    contact = her_contact(row)
    if row["status"] in (DUE, OVERDUE):
        message = {
            "en": "Your check-up after the birth is due now. Please contact your hospital.",
            "ur": "پیدائش کے بعد آپ کا معائنہ اب ہونا ہے۔ براہِ کرم اپنے ہسپتال سے رابطہ کریں۔",
        }
    else:
        opens_at = row["window"]["opens_at"]
        if tz is not None:
            opens_at = opens_at.astimezone(tz)
        message = {
            "en": f"Your next check-up after the birth is from {opens_at:%d %b %Y}.",
            "ur": f"پیدائش کے بعد آپ کا اگلا معائنہ {opens_at:%d %b %Y} سے ہے۔",
        }
    return {**contact, "message": message}
