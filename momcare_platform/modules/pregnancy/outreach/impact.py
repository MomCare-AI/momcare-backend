"""The donor and impact report (Phase 22, design N6).

What an NGO can show a funder about a period (and, optionally, one programme):
women reached, home visits, screenings and how many were out of range,
referrals and how many ended enrolled, camps, bands, emergencies and their
response times, supplies handed out, and survey ratings.

**De-identified, by construction.** Counts and quantities only: no name, phone,
member, case, band or survey-response id appears anywhere in the result (a
test walks every key). Every count of people -- or of events about people
(visits, screenings, referrals, cases) -- of 1 to 4 is shown as ``"<5"`` (the
NGO reports' existing rule, ``outreach.services.SUPPRESS_BELOW``); a share is
given only when both its parts are 0 or at least 5 (so "2 of 40" cannot be
read back from "5 %"); response times and rating means need 5 or more cases.
Supply quantities, camps held and bands are not about people and are shown as
they are. Survey free text never appears.

**SDG 3.1 as context, not a claim.** Target 3.1 (maternal mortality below 70
per 100,000 live births by 2030) frames the work; its two indicators are
listed ``not_computable`` with the reason -- the NGO has no deaths or
live-birth denominators and never sees birth outcomes (design §7). Nothing in
this report is a mortality or skilled-attendance figure.

**Programme scope.** With ``programme``, the sections that can be attributed
to it are narrowed to it (its camps and their screenings and referrals, its
beneficiaries and the bands they hold, its surveys, supplies taken to its
camps); the others (home visits, emergencies, the register) cannot be, and say
``scope: "ngo"``. Every section names its scope.

Computed on request with aggregate queries (a fixed number, tested).
"""

from __future__ import annotations

from datetime import date

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.utils import timezone

from momcare_model import safety_net
from momcare_platform.modules.pregnancy.outreach.services import (
    SUPPRESS_BELOW,
    SUPPRESSED,
    OutreachError,
    _minutes,
    people,
    period,
)

SCOPE_NGO = "ngo"
SCOPE_PROGRAMME = "programme"

SDG_CONTEXT = {
    "goal": "Sustainable Development Goal 3: ensure healthy lives and promote well-being for all at all ages.",
    "target": (
        "Target 3.1: by 2030, reduce the global maternal mortality ratio to less than 70 per 100,000 live births."
    ),
    "how_this_report_relates": (
        "The figures below are process indicators -- women reached, screened, referred and enrolled in antenatal "
        "care, and emergencies answered -- that contribute to target 3.1. They are not a measure of it."
    ),
    "indicators": [
        {
            "code": "3.1.1",
            "title": "Maternal mortality ratio",
            "status": "not_computable",
            "reason": (
                "Needs maternal deaths and the number of live births in a defined population. The NGO records "
                "neither: MomCare holds no death records and no population denominator."
            ),
        },
        {
            "code": "3.1.2",
            "title": "Proportion of births attended by skilled health personnel",
            "status": "not_computable",
            "reason": (
                "Needs the place and attendant of every birth among the women served. Birth outcomes stay in "
                "the hospital's record, which the NGO never reads."
            ),
        },
    ],
    "source": "United Nations, Sustainable Development Goals, Goal 3 targets and indicators (SDG indicator "
    "framework, A/RES/71/313).",
}


def share(part: int, whole: int) -> float | None:
    """A percentage, or None when the part or the rest would single someone
    out (1 to 4) or there is nothing to divide by."""
    # Review batch 60: the rest (whole - part) is read back from the share too.
    if whole < SUPPRESS_BELOW or 0 < part < SUPPRESS_BELOW or 0 < whole - part < SUPPRESS_BELOW:
        return None
    return round(100 * part / whole, 1)


def _resolve_programme(ngo_id, programme_id):
    from momcare_platform.modules.pregnancy.outreach.models import Programme  # noqa: PLC0415

    if not programme_id:
        return None
    try:
        programme = Programme.objects.filter(ngo_id=ngo_id, pk=programme_id).first()
    except DjangoValidationError, ValueError:  # a malformed id is simply not one of theirs
        programme = None
    if programme is None:
        raise OutreachError("Programme not found.", "programme_not_found", status=404, field="programme")
    return programme


def build_impact(ngo_id, *, start: date | None = None, end: date | None = None, programme_id=None) -> dict:
    from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.bands.models import BandLoan  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.community.camps import effective  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.community.models import (  # noqa: PLC0415
        CommunityMember,
        CommunityReferral,
        HomeVisit,
        ScreeningResult,
    )
    from momcare_platform.modules.pregnancy.emergencies.models import EmergencyCase  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.outreach.models import (  # noqa: PLC0415
        Beneficiary,
        HealthCamp,
        Survey,
        SurveyResponse,
    )
    from momcare_platform.modules.pregnancy.outreach.surveys import (  # noqa: PLC0415
        Q_RATING,
        RATING_SCALE,
        protected_counts,
    )
    from momcare_platform.modules.pregnancy.supplies import services as supplies  # noqa: PLC0415

    since, until, start_day, end_day = period(start, end)
    programme = _resolve_programme(ngo_id, programme_id)
    narrowed = SCOPE_PROGRAMME if programme is not None else SCOPE_NGO
    ngo_row = Ngo.objects.filter(pk=ngo_id).first()
    ngo = {"name": ngo_row.name if ngo_row else "", "badge": (ngo_row.badge if ngo_row else None) or ""}

    # ── Camps (attributable to a programme) ─────────────────────────────────
    camps = HealthCamp.objects.filter(ngo_id=ngo_id, starts_at__gte=since, starts_at__lt=until)
    if programme is not None:
        camps = camps.filter(programme=programme)
    camp_counts = camps.aggregate(
        held=Count("pk", filter=Q(status=HealthCamp.STATUS_COMPLETED)),
        cancelled=Count("pk", filter=Q(status=HealthCamp.STATUS_CANCELLED)),
        attendance=Sum("actual_attendance", filter=Q(status=HealthCamp.STATUS_COMPLETED)),
    )

    # ── Screenings: at home (NGO-wide) and at camps (attributable) ──────────
    in_period = Q(ngo_id=ngo_id, measured_at__gte=since, measured_at__lt=until)
    screenings = effective(ScreeningResult.objects.filter(in_period))
    if programme is not None:
        screenings = screenings.filter(context=ScreeningResult.CONTEXT_CAMP, camp__programme=programme)
    out_of_range = Q(level__in=[safety_net.MEDIUM, safety_net.HIGH])
    screen = screenings.aggregate(
        total=Count("pk"),
        levelled=Count("pk", filter=~Q(level="")),
        at_home=Count("pk", filter=~Q(context=ScreeningResult.CONTEXT_CAMP)),
        at_camps=Count("pk", filter=Q(context=ScreeningResult.CONTEXT_CAMP)),
        walk_ins=Count("pk", filter=Q(member__isnull=True)),
        out_of_range=Count("pk", filter=out_of_range),
        high=Count("pk", filter=Q(level=safety_net.HIGH)),
    )

    # ── Home visits and the register (NGO-wide only) ────────────────────────
    visits = HomeVisit.objects.filter(
        ngo_id=ngo_id, visited_at__gte=since, visited_at__lt=until, corrections__isnull=True
    )
    visit_counts = visits.aggregate(
        total=Count("pk"),
        with_danger_sign=Count("pk", filter=~Q(danger_severity="none")),
        referred=Count("pk", filter=Q(outcome=HomeVisit.OUTCOME_REFERRAL)),
    )
    reached = CommunityMember.objects.filter(ngo_id=ngo_id).filter(
        Exists(HomeVisit.objects.filter(member=OuterRef("pk"), visited_at__gte=since, visited_at__lt=until))
        | Exists(ScreeningResult.objects.filter(member=OuterRef("pk"), measured_at__gte=since, measured_at__lt=until))
    )
    if programme is not None:
        reached = CommunityMember.objects.filter(ngo_id=ngo_id).filter(
            Exists(
                ScreeningResult.objects.filter(
                    member=OuterRef("pk"),
                    camp__programme=programme,
                    measured_at__gte=since,
                    measured_at__lt=until,
                )
            )
        )
    reach = {
        "scope": narrowed,
        "women_reached": people(reached.count()),
        "camp_walk_ins_screened": people(screen["walk_ins"]),
        "newly_registered": people(
            CommunityMember.objects.filter(ngo_id=ngo_id, created_at__gte=since, created_at__lt=until).count()
        )
        if programme is None
        else None,
        "definition": "Women of the NGO's register with a home visit or a screening in the period"
        + (" at the programme's camps" if programme is not None else "")
        + "; walk-ins screened at camps without consent are counted separately (no identity is kept).",
    }

    # ── Referrals (attributable through their camp screening) ───────────────
    referrals = CommunityReferral.objects.filter(ngo_id=ngo_id, sent_at__gte=since, sent_at__lt=until).exclude(
        status=CommunityReferral.STATUS_CANCELLED
    )
    if programme is not None:
        referrals = referrals.filter(screening__camp__programme=programme)
    referral_counts = referrals.aggregate(
        sent=Count("pk"),
        emergency=Count("pk", filter=Q(urgency="emergency")),
        enrolled=Count("pk", filter=Q(status=CommunityReferral.STATUS_ENROLLED)),
        not_enrolled=Count("pk", filter=Q(status=CommunityReferral.STATUS_NOT_ENROLLED)),
        did_not_attend=Count("pk", filter=Q(status=CommunityReferral.STATUS_DID_NOT_ATTEND)),
        still_open=Count("pk", filter=Q(status__in=CommunityReferral.OPEN_STATUSES)),
    )

    # ── Bands (equipment: not suppressed) ───────────────────────────────────
    loans = BandLoan.objects.filter(ngo_id=ngo_id, loaned_at__gte=since, loaned_at__lt=until)
    beneficiaries = Beneficiary.objects.filter(ngo_id=ngo_id)
    if programme is not None:
        beneficiaries = beneficiaries.filter(programme=programme)
        loans = loans.filter(application_id__in=beneficiaries.values("band_application_id"))
    bands = {
        "scope": narrowed,
        "lent_in_period": loans.count(),
        "returned_in_period": loans.filter(returned_at__isnull=False).count(),
    }
    beneficiary_counts = beneficiaries.aggregate(
        active=Count("pk", filter=Q(exited_at__isnull=True)),
        enrolled=Count("pk", filter=Q(enrolled_at__gte=since, enrolled_at__lt=until)),
    )

    # ── Emergencies (NGO-wide only) ─────────────────────────────────────────
    cases = list(
        EmergencyCase.objects.filter(owner_ngo_id=ngo_id, requested_at__gte=since, requested_at__lt=until).only(
            "status", "requested_at", "accepted_at", "arrived_at", "handed_over_at"
        )
    )
    emergencies = {
        "scope": SCOPE_NGO,
        "answered": people(len(cases)),
        "handed_to_hospital": people(sum(1 for c in cases if c.handed_over_at is not None)),
        "response_times": {
            "request_to_accept": _minutes([c.seconds_to_accept for c in cases if c.seconds_to_accept is not None]),
            "request_to_arrival": _minutes([c.seconds_to_arrive for c in cases if c.seconds_to_arrive is not None]),
        },
    }

    # ── Supplies (quantities, not people) ───────────────────────────────────
    supply_filter = Q(ngo_id=ngo_id, occurred_at__gte=since, occurred_at__lt=until)
    if programme is not None:
        supply_filter &= Q(camp__programme=programme)
    supplies_section = {"scope": narrowed, "handed_out": supplies.handed_out(supply_filter)}

    # ── Surveys: rating means only (never free text) ────────────────────────
    surveys = Survey.objects.filter(ngo_id=ngo_id).exclude(status=Survey.STATUS_DRAFT)
    if programme is not None:
        surveys = surveys.filter(programme=programme)
    survey_list = list(surveys.order_by("created_at"))
    answers_by_survey: dict = {}
    for survey_id, answers in SurveyResponse.objects.filter(
        survey__in=[s.pk for s in survey_list], created_at__gte=since, created_at__lt=until
    ).values_list("survey_id", "answers"):
        answers_by_survey.setdefault(survey_id, []).append(answers)
    survey_rows = []
    for survey in survey_list:
        given = answers_by_survey.get(survey.pk, [])
        if not given:
            continue
        ratings = []
        for question in survey.questions:
            if question["type"] != Q_RATING:
                continue
            values = [a[question["code"]] for a in given if question["code"] in a]
            # Review batch 42: the survey's own results hide small answer
            # counts (batch 36); a mean beside them gives them back (5 answers,
            # mean 4.8 = four 5s and one 4). Same rule as surveys.results.
            counts = protected_counts({str(v): values.count(v) for v in RATING_SCALE})
            hides = any(not isinstance(n, int) for n in counts.values())
            ratings.append(
                {
                    "question": question["text"],
                    "answers": people(len(values)),
                    "mean_out_of_5": (
                        round(sum(values) / len(values), 1) if len(values) >= SUPPRESS_BELOW and not hides else None
                    ),
                }
            )
        survey_rows.append({"survey": survey.title, "responses": people(len(given)), "ratings": ratings})

    return {
        # Named so no key reads "name": the report is checked for identity keys.
        "ngo_name": ngo["name"],
        "ngo_badge": ngo["badge"] or None,
        "period": {"from": start_day, "to": end_day},
        "programme": (
            {"title": programme.name, "funder": programme.funder or None} if programme is not None else None
        ),
        "generated_at": timezone.now(),
        "suppression": (
            f"Counts of 1 to {SUPPRESS_BELOW - 1} people (or of visits, screenings, referrals or cases about them) "
            f"are shown as '{SUPPRESSED}'; a percentage only when both its parts are 0 or {SUPPRESS_BELOW}+; "
            f"response times and rating means need {SUPPRESS_BELOW} or more. Supply quantities, camps and bands "
            "are not about people and are shown as they are."
        ),
        "sdg_context": SDG_CONTEXT,
        "reach": reach,
        "home_visits": {
            "scope": SCOPE_NGO,
            "visits": people(visit_counts["total"]),
            "with_a_danger_sign": people(visit_counts["with_danger_sign"]),
            "ended_in_a_referral": people(visit_counts["referred"]),
        },
        "screenings": {
            "scope": narrowed,
            "screenings": people(screen["total"]),
            # The two parts add up to the exact total, so a lone "<5" part was
            # the total minus the other (review batch 42): never hide one alone.
            **protected_counts({"at_home_visits": screen["at_home"], "at_camps": screen["at_camps"]}),
            "out_of_range": people(screen["out_of_range"]),
            "out_of_range_percent": share(screen["out_of_range"], screen["levelled"]),
            "refer_today": people(screen["high"]),
            "evaluated_with": "MomCare's safety-net platform table (WHO blood pressure and haemoglobin lines, "
            "MEOWS, ADA glucose); the NGO's own screening, not a diagnosis.",
        },
        "referrals": {
            "scope": narrowed,
            "sent": people(referral_counts["sent"]),
            "emergency": people(referral_counts["emergency"]),
            "enrolled_at_a_hospital": people(referral_counts["enrolled"]),
            "enrolled_percent": share(referral_counts["enrolled"], referral_counts["sent"]),
            "not_enrolled": people(referral_counts["not_enrolled"]),
            "did_not_attend": people(referral_counts["did_not_attend"]),
            "still_open": people(referral_counts["still_open"]),
        },
        "camps": {
            "scope": narrowed,
            "held": camp_counts["held"],
            "cancelled": camp_counts["cancelled"],
            "attendance": people(camp_counts["attendance"] or 0),
        },
        "programmes": {
            "scope": narrowed,
            "beneficiaries_active": people(beneficiary_counts["active"]),
            "beneficiaries_enrolled_in_period": people(beneficiary_counts["enrolled"]),
        },
        "bands": bands,
        "emergencies": emergencies,
        "supplies": supplies_section,
        "surveys": {"scope": narrowed, "results": survey_rows, "free_text": "Never included."},
        "not_reviewed": "Screening levels use thresholds not yet reviewed by an obstetrician.",
    }


SECTIONS = (
    "reach",
    "home_visits",
    "screenings",
    "referrals",
    "camps",
    "programmes",
    "bands",
    "emergencies",
    "supplies",
    "surveys",
)


def rows(report: dict) -> list[tuple[str, str, str]]:
    """(section, measure, value) rows for the CSV and the PDF tables."""
    out: list[tuple[str, str, str]] = [
        ("period", "from", str(report["period"]["from"])),
        ("period", "to", str(report["period"]["to"])),
    ]
    if report["programme"]:
        out.append(("period", "programme", report["programme"]["title"]))

    def walk(section: str, prefix: str, value) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                walk(section, f"{prefix}{key}.", inner)
        elif isinstance(value, list):
            for entry in value:
                if section == "supplies":
                    out.append((section, f"{prefix}{entry['item']} ({entry['unit']})", str(entry["quantity"])))
                elif section == "surveys":
                    out.append((section, f"{entry['survey']}.responses", str(entry["responses"])))
                    for rating in entry["ratings"]:
                        mean = rating["mean_out_of_5"]
                        out.append(
                            (section, f"{entry['survey']}.{rating['question']}", "" if mean is None else str(mean))
                        )
        else:
            out.append((section, prefix.rstrip("."), "" if value is None else str(value)))

    for section in SECTIONS:
        walk(section, "", report[section])
    return out


def render_pdf(report: dict) -> bytes:
    """The report as a PDF (``core/common/pdf.py``: DejaVu Sans, English)."""
    from momcare_platform.core.common.pdf import render_pdf as render  # noqa: PLC0415

    sdg = report["sdg_context"]
    programme = report["programme"]
    lines = [f"{report['ngo_name']} ({report['ngo_badge']})" if report["ngo_badge"] else report["ngo_name"]]
    lines.append(f"Period: {report['period']['from']} to {report['period']['to']}")
    if programme:
        funder = f" (funder: {programme['funder']})" if programme["funder"] else ""
        lines.append(f"Programme: {programme['title']}{funder}")
    lines += [
        f"Generated {timezone.now():%Y-%m-%d %H:%M} UTC from MomCare.",
        sdg["target"],
        sdg["how_this_report_relates"],
        *(f"Indicator {i['code']} ({i['title']}): not computable. {i['reason']}" for i in sdg["indicators"]),
        report["suppression"],
        report["not_reviewed"],
    ]
    grouped: dict[str, list[list[str]]] = {}
    for section, measure, value in rows(report):
        if section == "period":
            continue
        if measure.endswith("scope") or measure.endswith("definition") or measure.endswith("evaluated_with"):
            continue
        grouped.setdefault(section, []).append([measure.replace("_", " "), value or "-"])
    tables = [([section.replace("_", " ").title(), "Value"], body) for section, body in grouped.items()]
    title = "Impact report" + (f": {programme['title']}" if programme else "")
    return render(title, lines, tables)
