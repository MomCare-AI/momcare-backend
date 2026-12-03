"""Which WHO antenatal contact a visit is, by default (Phase 16).

WHO recommendations on antenatal care for a positive pregnancy experience,
Geneva 2016 (ISBN 978-92-4-154991-2), Chapter 3.E, Table 3: eight contacts --
the first up to 12 weeks, then at 20, 26, 30, 34, 36, 38 and 40 weeks (the
same source ``reports/anc.py`` cites).

**Builder's call, not WHO's**: a visit is given the first contact whose target
week it has not yet passed (up to 12 completed weeks -> 1, 13-20 -> 2, 21-26 ->
3, ... 39 and later -> 8). WHO names target weeks, not windows; the windows
and the due/overdue rule are Phase 17's schedule (C1). The clinician can
always set the number. Unknown gestational age -> no default.
"""

from __future__ import annotations

# Target week of each contact, in order (WHO ANC 2016, Table 3).
CONTACT_TARGET_WEEKS = (12, 20, 26, 30, 34, 36, 38, 40)
CONTACT_COUNT = len(CONTACT_TARGET_WEEKS)
SOURCE = (
    "WHO recommendations on antenatal care for a positive pregnancy experience. Geneva: WHO, 2016, "
    "Chapter 3.E, Table 3 (eight contacts: up to 12 weeks, then 20, 26, 30, 34, 36, 38, 40 weeks)."
)


def default_contact_number(gestational_age) -> int | None:
    if gestational_age is None:
        return None
    weeks = gestational_age.weeks
    for number, target in enumerate(CONTACT_TARGET_WEEKS, start=1):
        if weeks <= target:
            return number
    return CONTACT_COUNT
