"""Obstetric history as flags (Phase 16, design C6).

Display, care activities and reminders only: **the risk engine does not read
any of this** (X3), the same rule ``Pregnancy.FACTOR_FIELDS``'s own comment
states. "Not reviewed by an obstetrician" applies to the interval line below.

- ``present`` / ``unanswered``: the booking-form answers (yes / never asked);
  "no" is neither.
- ``derived``: values computed on read, never stored. Today one:
  the **interpregnancy interval** -- from the end of her previous pregnancy
  (``previous_birth_date``) to the start of this one (LMP, or EDD - 280 days),
  flagged when it is under 24 months. Source: WHO, *Report of a WHO technical
  consultation on birth spacing*, Geneva 2005 (recommends waiting at least 24
  months after a live birth before the next pregnancy). Either date missing ->
  unknown (``None``), never "no".
"""

from __future__ import annotations

from datetime import date, timedelta

from momcare_platform.core.common.obstetrics import PREGNANCY_LENGTH_DAYS

SHORT_INTERVAL_MONTHS = 24  # WHO 2005 birth-spacing consultation
SOURCE_WHO_SPACING = (
    "WHO. Report of a WHO technical consultation on birth spacing. Geneva, 13-15 June 2005 "
    "(at least 24 months from a live birth to the next pregnancy)."
)


def pregnancy_start(pregnancy) -> date | None:
    """First day of this pregnancy by dates: the LMP, else EDD - 280 days."""
    if pregnancy.lmp is not None:
        return pregnancy.lmp
    if pregnancy.edd is not None:
        return pregnancy.edd - timedelta(days=PREGNANCY_LENGTH_DAYS)
    return None


def whole_months_between(earlier: date, later: date) -> int:
    """Completed calendar months from ``earlier`` to ``later`` (negative if reversed)."""
    months = (later.year - earlier.year) * 12 + (later.month - earlier.month)
    if later.day < earlier.day:
        months -= 1
    return months


def interpregnancy_interval(pregnancy) -> dict:
    start = pregnancy_start(pregnancy)
    previous = getattr(pregnancy, "previous_birth_date", None)
    if start is None or previous is None or previous > start:
        # A previous birth "after" this pregnancy began is a typing error; it
        # is shown as unknown rather than as a negative interval.
        return {"months": None, "days": None, "short": None, "threshold_months": SHORT_INTERVAL_MONTHS}
    months = whole_months_between(previous, start)
    return {
        "months": months,
        "days": (start - previous).days,
        "short": months < SHORT_INTERVAL_MONTHS,
        "threshold_months": SHORT_INTERVAL_MONTHS,
    }


def risk_factors(pregnancy) -> dict:
    interval = interpregnancy_interval(pregnancy)
    derived = []
    if interval["short"]:
        derived.append("short_interpregnancy_interval")
    return {
        "present": pregnancy.present_factors,
        "unanswered": pregnancy.unanswered_factors,
        "derived": derived,
        "interpregnancy_interval": interval,
        "sources": {"short_interpregnancy_interval": SOURCE_WHO_SPACING},
        "affects_risk_score": False,
        "clinical_review": "Not reviewed by an obstetrician.",
    }


def risk_factor_count(pregnancy) -> int:
    """Answered-yes factors plus derived flags -- the patient list's number."""
    interval = interpregnancy_interval(pregnancy)
    return len(pregnancy.present_factors) + (1 if interval["short"] else 0)


# ── Prefill from her earlier pregnancies on the platform ─────────────────────

# Answers that stay true of her once they were "yes" in an earlier pregnancy:
# history ("previous ..."), and long-term conditions. Not multiple_pregnancy,
# which is about one pregnancy only.
CARRIED_YES = (
    "previous_c_section",
    "previous_preeclampsia",
    "previous_gestational_diabetes",
    "previous_preterm_birth",
    "previous_pph",
    "previous_stillbirth",
    "chronic_hypertension",
    "diabetes",
    "chronic_kidney_disease",
    "autoimmune_disease",
)
PRETERM_BEFORE_WEEKS = 37


def prefill_suggestions(patient) -> dict:
    """Suggested history for a new pregnancy, from her earlier ones on this
    record. **Suggestions only**: nothing is saved until staff save the
    pregnancy (design C6). Phase 18's birth record will add what it knows (a
    caesarean or PPH at the birth itself); until then the evidence is the
    earlier pregnancies' own answers, their outcome and dates."""
    from momcare_platform.core.common.obstetrics import calculate_gestational_age  # noqa: PLC0415
    from momcare_platform.core.patients.models import Pregnancy  # noqa: PLC0415

    earlier = list(patient.pregnancies.exclude(status=Pregnancy.STATUS_ACTIVE).order_by("created_at"))
    suggestions: dict[str, dict] = {}

    def suggest(field: str, value, reason: str, pregnancy) -> None:
        suggestions.setdefault(field, {"value": value, "reason": reason, "from_pregnancy_id": str(pregnancy.pk)})

    for pregnancy in reversed(earlier):  # the most recent evidence first
        for field in CARRIED_YES:
            if getattr(pregnancy, field) == Pregnancy.YES:
                suggest(field, Pregnancy.YES, "Answered yes in an earlier pregnancy.", pregnancy)
        if pregnancy.status == Pregnancy.STATUS_STILLBIRTH:
            suggest("previous_stillbirth", Pregnancy.YES, "An earlier pregnancy ended in a stillbirth.", pregnancy)
        if pregnancy.status == Pregnancy.STATUS_DELIVERED and pregnancy.outcome_date and pregnancy.edd:
            age = calculate_gestational_age(pregnancy.edd, pregnancy.outcome_date)
            if age is not None and age.weeks < PRETERM_BEFORE_WEEKS:
                suggest(
                    "previous_preterm_birth",
                    Pregnancy.YES,
                    f"An earlier pregnancy was delivered at {age} (before {PRETERM_BEFORE_WEEKS} weeks).",
                    pregnancy,
                )

    # Review batch 41: only a birth is a "previous birth". A miscarriage,
    # termination or an episode closed without one (lost to follow-up, care
    # moved -- end_episode stamps today) was offered as her last birth, and the
    # interval rule then flagged a short interval it was never about.
    ended = [
        p
        for p in earlier
        if p.outcome_date is not None and p.status in (Pregnancy.STATUS_DELIVERED, Pregnancy.STATUS_STILLBIRTH)
    ]
    if ended:
        last = max(ended, key=lambda p: p.outcome_date)
        suggestions["previous_birth_date"] = {
            "value": last.outcome_date.isoformat(),
            "reason": f"Her last pregnancy on this record ended on this date ({last.get_status_display()}).",
            "from_pregnancy_id": str(last.pk),
        }
    return {
        "patient_id": str(patient.pk),
        "based_on": [{"pregnancy_id": str(p.pk), "status": p.status, "outcome_date": p.outcome_date} for p in earlier],
        "suggestions": suggestions,
        "detail": "Suggestions only: nothing is saved until the pregnancy is saved.",
    }
