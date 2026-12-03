"""The WHO eight-contact antenatal schedule and its per-contact checklist
(Phase 17, design C1).

Pure functions over dates and a pregnancy's visits: nothing is stored. The
status of every contact is derived on read (design X9), from the EDD (one home
for gestational age, ``core/common/obstetrics.py``) and the ``contact_number``
a clinician gave each ``ClinicalVisit``. ``patients_with_overdue_anc_contact``
writes the same rule as SQL for the care activity; a test checks the two agree
on every boundary.

Source of the contacts: WHO recommendations on antenatal care for a positive
pregnancy experience, Geneva 2016 (ISBN 978-92-4-154991-2), recommendation E.7
(a minimum of eight contacts) and Chapter 3.E, Table 3 (the first contact up to
12 weeks, then 20, 26, 30, 34, 36, 38 and 40 weeks) -- ``contacts.py``.

**The window rule is ours, not WHO's** (WHO names target weeks only). In days
of gestation (``GA``) for contact *n* with target week ``T[n]``:

- ``due``      from ``T[n-1] + 1 week`` (contact 1: from conception) up to and
               including ``T[n] + 1 week + 6 days`` (contact 1: up to 12+6);
- ``overdue``  after that, until the next contact's target week (empty for
               34, 36 and 38 weeks, whose next target is two weeks later);
               contact 8 stays overdue until the pregnancy ends;
- ``missed``   once the next target week is reached, **or** a later contact
               has been done (she was seen for a later one), **or** her first
               contact here came after the window had closed
               (``before_booking: true`` -- the hospital never had the chance);
- ``upcoming`` before the window opens; ``done`` when a visit holds it;
- ``not_applicable`` once the pregnancy has ended (a contact already missed
  stays missed); ``unknown`` without an EDD (absent is not zero).

Not reviewed by an obstetrician.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from momcare_platform.core.common.obstetrics import PREGNANCY_LENGTH_DAYS
from momcare_platform.modules.pregnancy.visits.contacts import CONTACT_COUNT, CONTACT_TARGET_WEEKS
from momcare_platform.modules.pregnancy.visits.contacts import SOURCE as CONTACTS_SOURCE

DONE = "done"
UPCOMING = "upcoming"
DUE = "due"
OVERDUE = "overdue"
MISSED = "missed"
NOT_APPLICABLE = "not_applicable"
UNKNOWN = "unknown"
STATUSES = (DONE, UPCOMING, DUE, OVERDUE, MISSED, NOT_APPLICABLE, UNKNOWN)

RULE = (
    "Windows are MomCare's own rule, not WHO's (WHO names target weeks only): a contact is due from one week "
    "after the previous target (the first from conception) to the end of the week after its own target (the "
    "first until 12+6); overdue after that until the next target week; missed once the next target is reached, "
    "a later contact is done, or her first contact here came after the window closed. Not reviewed by an "
    "obstetrician."
)

# ── Windows (days of gestation) ──────────────────────────────────────────────


@dataclass(frozen=True)
class Window:
    number: int
    target_week: int
    due_from: int  # first day due (GA days)
    due_until: int  # first day AFTER the due window
    missed_from: int | None  # the next target (GA days); None for the last contact

    @property
    def overdue_days(self) -> tuple[int, int | None] | None:
        """``[start, end)`` of the overdue window, or None when it is empty."""
        if self.missed_from is not None and self.missed_from <= self.due_until:
            return None
        return self.due_until, self.missed_from


def _window(number: int) -> Window:
    target = CONTACT_TARGET_WEEKS[number - 1]
    if number == 1:
        due_from, due_until = 0, (target + 1) * 7  # up to and including 12+6
    else:
        due_from = (CONTACT_TARGET_WEEKS[number - 2] + 1) * 7
        due_until = (target + 2) * 7  # up to and including target + 1 week + 6 days
    missed_from = CONTACT_TARGET_WEEKS[number] * 7 if number < CONTACT_COUNT else None
    return Window(number, target, due_from, due_until, missed_from)


WINDOWS: tuple[Window, ...] = tuple(_window(n) for n in range(1, CONTACT_COUNT + 1))


# ── The checklist (WHO ANC 2016 recommendations) ─────────────────────────────

AT_EVERY_CONTACT = "every_contact"
AT_BOOKING = "booking"  # her first contact here, whichever number it is

CHECKLIST_VALUES = ("done", "not_done", "declined", "not_applicable")


@dataclass(frozen=True)
class ChecklistItem:
    code: str
    label: str
    recommendation: str  # WHO ANC 2016 recommendation number
    # AT_EVERY_CONTACT, AT_BOOKING, or a tuple of contact numbers.
    expected_at: str | tuple[int, ...]
    # "who" when WHO's own text says when; "ours" when the placement is our call.
    timing_basis: str
    note: str = ""


# Wording is our own (design X15: WHO text is CC BY-NC-SA 3.0 IGO; we cite the
# recommendation number, never its sentences). Each item names the
# recommendation it implements; none exists without one. BP and weight are not
# items: they are measured at every contact and read from the visit itself.
CHECKLIST: tuple[ChecklistItem, ...] = (
    ChecklistItem(
        "ifa_supplementation",
        "Daily iron and folic acid: supply and use checked",
        "A.2.1",
        AT_EVERY_CONTACT,
        "ours",
        "WHO recommends daily supplementation throughout pregnancy; checking supply and use at each contact is "
        "our placement. Recording it never prescribes anything.",
    ),
    ChecklistItem(
        "hb_test",
        "Haemoglobin / full blood count for anaemia",
        "B.1.1",
        AT_BOOKING,
        "ours",
        "WHO names the test method, not the timing; at her first contact is our placement.",
    ),
    ChecklistItem(
        "urine_culture",
        "Midstream urine culture (or Gram stain) for asymptomatic bacteriuria",
        "B.1.2",
        AT_BOOKING,
        "ours",
        "WHO names the method, not the timing; at her first contact is our placement.",
    ),
    ChecklistItem(
        "ipv_enquiry",
        "Clinical enquiry about intimate partner violence",
        "B.1.3",
        AT_BOOKING,
        "ours",
        "Context-specific in WHO: considered when assessing conditions IPV may cause or complicate, where "
        "referral and support can be offered.",
    ),
    ChecklistItem(
        "tobacco_enquiry",
        "Asked about tobacco use and second-hand smoke",
        "B.1.5",
        AT_EVERY_CONTACT,
        "who",
        "WHO: as early as possible in pregnancy and at every antenatal care visit.",
    ),
    ChecklistItem(
        "substance_use_enquiry",
        "Asked about alcohol and other substance use",
        "B.1.6",
        AT_EVERY_CONTACT,
        "who",
        "WHO: as early as possible in pregnancy and at every antenatal care visit.",
    ),
    ChecklistItem(
        "hiv_syphilis_test",
        "HIV and syphilis testing offered",
        "B.1.7",
        AT_BOOKING,
        "ours",
        "WHO: provider-initiated testing as part of antenatal care (routine in high-prevalence settings); at "
        "her first contact is our placement.",
    ),
    ChecklistItem(
        "glucose_screen",
        "Screened for hyperglycaemia (classified by the WHO 2013 criteria)",
        "B.1.4",
        (3,),
        "ours",
        "WHO classifies hyperglycaemia found at any time in pregnancy; the 24-28-week screen (ADA Standards of "
        "Care 2025, section 2) falls at contact 3 (26 weeks). See the gdm_screen clinical reminder.",
    ),
    ChecklistItem(
        "ultrasound_before_24_weeks",
        "One ultrasound scan before 24 weeks",
        "B.2.4",
        (1, 2),
        "who",
        "WHO: one scan before 24 weeks; contacts 1 and 2 are the two before 24 weeks. Done once is enough.",
    ),
    ChecklistItem(
        "tetanus_vaccination",
        "Tetanus (TT/Td) vaccination status checked",
        "C.5",
        AT_BOOKING,
        "ours",
        "WHO: depending on previous vaccination; the doses themselves are recorded on the td_vaccination "
        "clinical reminder.",
    ),
)
CHECKLIST_BY_CODE = {item.code: item for item in CHECKLIST}
CHECKLIST_SOURCE = (
    "WHO recommendations on antenatal care for a positive pregnancy experience. Geneva: WHO, 2016 "
    "(ISBN 978-92-4-154991-2), recommendations as numbered; our own wording (CC BY-NC-SA 3.0 IGO)."
)


def checklist_catalogue() -> list[dict]:
    return [
        {
            "code": item.code,
            "label": item.label,
            "recommendation": f"WHO ANC 2016 {item.recommendation}",
            "expected_at": list(item.expected_at) if isinstance(item.expected_at, tuple) else item.expected_at,
            "timing_basis": item.timing_basis,
            "note": item.note,
        }
        for item in CHECKLIST
    ]


# ── Status of each contact ───────────────────────────────────────────────────


@dataclass(frozen=True)
class VisitFact:
    """What the schedule needs of one visit."""

    id: str
    contact_number: int | None
    visited_on: date
    checklist: dict = field(default_factory=dict)
    blood_pressure: bool = False
    weight: bool = False


def pregnancy_start(edd: date | None) -> date | None:
    return edd - timedelta(days=PREGNANCY_LENGTH_DAYS) if edd else None


def _status(
    window: Window,
    *,
    ga_days: int,
    done: bool,
    later_done: bool,
    booked_on: date | None,
    start: date,
) -> tuple[str, bool]:
    """(status, before_booking) on a day the pregnancy is ongoing."""
    if done:
        return DONE, False
    if ga_days < window.due_from:
        return UPCOMING, False
    closes_on = start + timedelta(days=window.due_until)
    before_booking = booked_on is not None and booked_on >= closes_on
    if ga_days < window.due_until:
        # Seen for a later contact already: this one's chance has gone.
        return (MISSED, False) if later_done else (DUE, False)
    if before_booking:
        return MISSED, True
    if later_done or (window.missed_from is not None and ga_days >= window.missed_from):
        return MISSED, False
    return OVERDUE, False


def contact_statuses(
    *,
    edd: date | None,
    today: date,
    visits: list[VisitFact],
    booked_on: date | None,
    ended_on: date | None = None,
    is_active: bool = True,
) -> list[dict]:
    """One entry per WHO contact: number, target week and date, window dates,
    status, ``before_booking`` and the visits that hold it.

    ``booked_on``: her first contact at this hospital (the earlier of the day
    the pregnancy was opened here and her first visit). ``ended_on``: the
    outcome date of an ended pregnancy (statuses are taken on that day, then
    anything still open becomes ``not_applicable``)."""
    held: dict[int, list[VisitFact]] = {}
    for visit in visits:
        if visit.contact_number:
            held.setdefault(visit.contact_number, []).append(visit)
    highest_done = max(held, default=0)
    start = pregnancy_start(edd)
    as_of = min(today, ended_on) if (not is_active and ended_on) else today
    ga_days = (as_of - start).days if start else None

    rows = []
    for window in WINDOWS:
        holding = sorted(held.get(window.number, []), key=lambda v: v.visited_on)
        if start is None or ga_days is None:
            status, before_booking = (DONE if holding else UNKNOWN), False
        else:
            status, before_booking = _status(
                window,
                ga_days=ga_days,
                done=bool(holding),
                later_done=highest_done > window.number,
                booked_on=booked_on,
                start=start,
            )
            if not is_active and status in (UPCOMING, DUE, OVERDUE):
                status = NOT_APPLICABLE
        overdue = window.overdue_days
        rows.append(
            {
                "number": window.number,
                "target_week": window.target_week,
                "target_date": start + timedelta(weeks=window.target_week) if start else None,
                "window": {
                    "due_from": start + timedelta(days=window.due_from) if start else None,
                    "due_until": start + timedelta(days=window.due_until - 1) if start else None,
                    "overdue_until": (
                        start + timedelta(days=overdue[1] - 1)
                        if start and overdue is not None and overdue[1] is not None
                        else None
                    ),
                    "missed_from": (
                        start + timedelta(days=window.missed_from) if start and window.missed_from else None
                    ),
                },
                "status": status,
                "before_booking": before_booking,
                "visits": holding,
            }
        )
    return rows


def next_contact(rows: list[dict]) -> dict | None:
    """The contact she should come for next: the earliest overdue or due one,
    else the first upcoming. None when every contact is settled or unknown."""
    for wanted in ((OVERDUE, DUE), (UPCOMING,)):
        for row in rows:
            if row["status"] in wanted:
                return row
    return None


def booking_contact_number(rows: list[dict]) -> int | None:
    """Where the "at booking" checklist items belong: the contact of her
    earliest visit, else the first contact still open."""
    dated = [(visit.visited_on, row["number"]) for row in rows for visit in row["visits"]]
    if dated:
        return min(dated)[1]
    for row in rows:
        if row["status"] in (DUE, OVERDUE, UPCOMING, UNKNOWN):
            return row["number"]
    return None


def expected_items(number: int, booking_number: int | None) -> list[ChecklistItem]:
    items = []
    for item in CHECKLIST:
        expected = item.expected_at
        if (
            expected == AT_EVERY_CONTACT
            or (expected == AT_BOOKING and number == booking_number)
            or (isinstance(expected, tuple) and number in expected)
        ):
            items.append(item)
    return items


_VALUE_RANK = {"done": 3, "declined": 2, "not_applicable": 1, "not_done": 0}


def _merged_checklist(visits: list[VisitFact]) -> dict[str, str]:
    """The recorded state of each item over the visits holding one contact
    (a second visit for the same contact can only add to the first)."""
    merged: dict[str, str] = {}
    for visit in visits:
        for code, value in (visit.checklist or {}).items():
            if code not in merged or _VALUE_RANK.get(value, -1) > _VALUE_RANK.get(merged[code], -1):
                merged[code] = value
    return merged


def visit_ref(visit: VisitFact) -> dict:
    return {"id": visit.id, "visited_on": visit.visited_on}


def staff_schedule(rows: list[dict]) -> dict:
    """Contacts with their checklist and measurements, plus a per-item summary."""
    booking = booking_contact_number(rows)
    contacts = []
    done_anywhere: dict[str, list[int]] = {}
    for row in rows:
        visits = row["visits"]
        recorded = _merged_checklist(visits)
        for code, value in recorded.items():
            if value == "done":
                done_anywhere.setdefault(code, []).append(row["number"])
        contacts.append(
            {
                **{k: v for k, v in row.items() if k != "visits"},
                "visits": [visit_ref(v) for v in visits],
                "measurements": (
                    {
                        "blood_pressure": any(v.blood_pressure for v in visits),
                        "weight": any(v.weight for v in visits),
                    }
                    if visits
                    else None
                ),
                "checklist": [
                    {
                        "code": item.code,
                        "label": item.label,
                        "recommendation": f"WHO ANC 2016 {item.recommendation}",
                        "recorded": recorded.get(item.code) if visits else None,
                    }
                    for item in expected_items(row["number"], booking)
                ],
            }
        )
    summary = [
        {
            "code": item.code,
            "label": item.label,
            "recommendation": f"WHO ANC 2016 {item.recommendation}",
            "done_at_contacts": done_anywhere.get(item.code, []),
        }
        for item in CHECKLIST
    ]
    return {"contacts": contacts, "booking_contact": booking, "checklist_summary": summary}


def counts(rows: list[dict]) -> dict[str, int]:
    tally = dict.fromkeys(STATUSES, 0)
    for row in rows:
        tally[row["status"]] += 1
    return tally


# ── Her app's wording (English + Urdu) ───────────────────────────────────────
# The Urdu is our own translation and has not been reviewed by a clinician or a
# professional translator (like the danger-sign catalogue's).

HER_LABELS = {
    DONE: {"en": "Done", "ur": "ہو گیا"},
    UPCOMING: {"en": "Coming up", "ur": "آنے والا"},
    DUE: {"en": "Due now", "ur": "اب ہونا ہے"},
    OVERDUE: {"en": "Overdue", "ur": "تاخیر ہو گئی"},
    MISSED: {"en": "Missed", "ur": "رہ گیا"},
    NOT_APPLICABLE: {"en": "No longer needed", "ur": "اب ضرورت نہیں"},
    UNKNOWN: {"en": "Date not known yet", "ur": "تاریخ ابھی معلوم نہیں"},
}


def her_next_message(row: dict | None) -> dict | None:
    if row is None:
        return None
    week, when = row["target_week"], row["target_date"]
    on = f" ({when:%d %b %Y})" if when else ""
    if row["status"] == OVERDUE:
        return {
            "en": f"Your check-up planned for around {week} weeks is overdue. Please contact your hospital to "
            "book it.",
            "ur": f"تقریباً {week} ہفتے پر ہونے والے آپ کے معائنے میں تاخیر ہو گئی ہے۔ براہِ کرم اپنے ہسپتال سے "
            "رابطہ کر کے وقت لیں۔",
        }
    if row["status"] == DUE:
        return {
            "en": f"Your check-up for around {week} weeks is due now. Please book it with your hospital.",
            "ur": f"تقریباً {week} ہفتے والا آپ کا معائنہ اب ہونا ہے۔ براہِ کرم اپنے ہسپتال سے وقت لیں۔",
        }
    return {
        "en": f"Your next check-up is around {week} weeks{on}.",
        "ur": f"آپ کا اگلا معائنہ تقریباً {week} ہفتے پر ہے{on}۔",
    }


def her_contact(row: dict) -> dict:
    """Her app's view of one contact: when and its state. No checklist, no
    window arithmetic, no visit ids."""
    return {
        "number": row["number"],
        "target_week": row["target_week"],
        "target_date": row["target_date"],
        "status": row["status"],
        "label": HER_LABELS[row["status"]],
    }


def her_next_contact(rows: list[dict]) -> dict | None:
    row = next_contact(rows)
    if row is None:
        return None
    return {**her_contact(row), "message": her_next_message(row)}


SOURCES = {
    "contacts": CONTACTS_SOURCE,
    "checklist": CHECKLIST_SOURCE,
}
