"""WHO antenatal-care indicators per hospital (``GET /api/reports/anc-indicators/``).

Only the indicators our data can compute honestly; every other one is listed
as not computable with the reason. All are **facility-based proportions over
the pregnancies this hospital holds**, not population coverage (which needs
the number of pregnant women in the catchment area, which we do not have).

Sources (see the Phase 12 design doc for the full table):

- **WHO-ANC16**: WHO recommendations on antenatal care for a positive
  pregnancy experience. Geneva: WHO, 2016 (ISBN 978-92-4-154991-2). The model
  of eight contacts, the first in the first 12 weeks (Chapter 3.E, Table 3);
  recommendation B.1.1 -- full blood count to diagnose anaemia in pregnancy.
- **WHO-SMART-ANC**: WHO SMART Guidelines, Antenatal care digital adaptation
  kit / FHIR implementation guide, indicator ANC.IND.01 "Percentage of pregnant
  women with first ANC contact before 12 weeks of gestation" (numerator:
  gestational age at first contact of 12 weeks or less; denominator: women
  with a first contact in the reporting period). Draft 0.3.0, 2025.
- **LATTOF-2020**: Lattof SR, Moran AC, Kidula N, Moller AB et al.
  Implementation of the new WHO antenatal care model for a positive pregnancy
  experience: a monitoring framework. BMJ Global Health 2020;5:e002605,
  Table 3 (blood pressure measured during ANC; in the third trimester).
- **WHO-HB24**: WHO. Guideline on haemoglobin cutoffs to define anaemia in
  individuals and populations. Geneva, 2024, Table 3 (pregnancy: < 11.0 g/dL
  in trimesters 1 and 3, < 10.5 g/dL in trimester 2; severe < 7.0) -- the same
  table, constants and trimester boundaries as the Phase 3 safety net
  (``momcare_model.safety_net``), imported, never retyped.

Gestational age has one home (CLAUDE.md): it is derived from the EDD
(``obstetrics.PREGNANCY_LENGTH_DAYS``); here the same arithmetic is written as
SQL so the whole cohort is counted in the database. A pregnancy without an EDD
has no gestational age and is excluded (and counted as excluded) wherever the
indicator needs one -- never guessed.

The cohort of every indicator: the pregnancies at this hospital (and branch
scope) whose **first contact** fell in the period. First contact = the earlier
of the day the pregnancy was opened here and the day of its first
staff-entered (``manual``) reading -- the first-visit labs of onboarding are
one (D20). Band windows and home lab uploads are not contacts.

Not reviewed by an obstetrician.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.db.models import (
    Case,
    Count,
    DecimalField,
    Exists,
    ExpressionWrapper,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.fields import DateField
from django.db.models.functions import Least, TruncDate
from django.utils import timezone

from momcare_model.safety_net import HB_SEVERE, HB_T1_T3_NORMAL_MIN, HB_T2_NORMAL_MIN, T2_FIRST_WEEK, T3_FIRST_WEEK
from momcare_platform.core.common.obstetrics import PREGNANCY_LENGTH_DAYS
from momcare_platform.modules.pregnancy.reports.aggregates import DaysBetween, percent
from momcare_platform.modules.pregnancy.reports.executive import pregnancies
from momcare_platform.modules.pregnancy.reports.scope import Period, ReportScope
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

FIRST_CONTACT_MAX_WEEKS = 12  # WHO-ANC16 / WHO-SMART-ANC ANC.IND.01: 12 weeks or less

SOURCES = {
    "WHO-ANC16": "WHO recommendations on antenatal care for a positive pregnancy experience. Geneva: WHO, 2016. "
    "ISBN 978-92-4-154991-2.",
    "WHO-SMART-ANC": "WHO SMART Guidelines, Antenatal care digital adaptation kit and FHIR implementation "
    "guide, indicator ANC.IND.01 (draft 0.3.0, 2025).",
    "LATTOF-2020": "Lattof SR, Moran AC, Kidula N, Moller AB et al. Implementation of the new WHO antenatal care "
    "model for a positive pregnancy experience: a monitoring framework. BMJ Glob Health 2020;5:e002605, Table 3.",
    "WHO-HB24": "WHO. Guideline on haemoglobin cutoffs to define anaemia in individuals and populations. Geneva, "
    "2024. Table 3.",
}

NOT_COMPUTABLE = [
    {
        "code": "anc_8_contacts",
        "name": "At least eight ANC contacts",
        "sources": ["WHO-ANC16", "LATTOF-2020"],
        "reason": "A WHO contact is a visit with a health worker delivering the package of care. We record "
        "readings (a band sends one every five minutes; none is a contact) and appointments since Phase 8, "
        "but contacts before a mother joined the platform, or at other facilities, are not recorded, and a "
        "completed appointment is not checked to be an ANC contact. Any count would be an undercount "
        "presented as a rate.",
    },
    {
        "code": "anc_4_contacts_coverage",
        "name": "ANC coverage, at least four visits",
        "sources": ["LATTOF-2020"],
        "reason": "A population coverage indicator: its denominator is live births / pregnant women in the "
        "area, which the platform does not hold; contacts are also incomplete (as above).",
    },
    {
        "code": "ultrasound_before_24_weeks",
        "name": "Ultrasound scan before 24 weeks",
        "sources": ["WHO-ANC16"],
        "reason": "Scans are not recorded as events. 'EDD from ultrasound' says the dating method, not when a "
        "scan was done.",
    },
    {
        "code": "syphilis_hiv_screening",
        "name": "Screening for syphilis / HIV during ANC",
        "sources": ["WHO-SMART-ANC", "LATTOF-2020"],
        "reason": "These tests are not among the analytes the platform records.",
    },
    {
        "code": "iron_folic_acid_90_days",
        "name": "Iron and folic acid supplements for 90+ days",
        "sources": ["WHO-SMART-ANC", "WHO-ANC16"],
        "reason": "Medicines are free text on the care plan; a supplement is not identified as iron/folic acid, "
        "and doses are confirmed only since Phase 8.",
    },
    {
        "code": "tetanus_vaccination",
        "name": "Tetanus toxoid vaccination",
        "sources": ["WHO-ANC16"],
        "reason": "Vaccinations are not recorded.",
    },
    {
        "code": "gdm_screening",
        "name": "Screening for gestational diabetes",
        "sources": ["WHO-ANC16"],
        "reason": "Glucose readings are recorded, but an oral glucose tolerance test is not distinguished from "
        "a fasting or random value.",
    },
    {
        "code": "experience_of_care",
        "name": "Women's experience of care",
        "sources": ["LATTOF-2020"],
        "reason": "No survey or feedback data is collected.",
    },
]


def _first_contact_cohort(scope: ReportScope, period: Period):
    first_manual = Subquery(
        VitalReading.objects.filter(pregnancy=OuterRef("pk"), source=VitalReading.SOURCE_MANUAL)
        .annotate(day=TruncDate("recorded_at", tzinfo=period.tz))
        .order_by("recorded_at")
        .values("day")[:1],
        output_field=DateField(),
    )
    # LEAST ignores a NULL (no manual reading): the opening day then stands.
    return (
        pregnancies(scope)
        .annotate(first_contact=Least(TruncDate("created_at", tzinfo=period.tz), first_manual))
        .filter(first_contact__gte=period.start, first_contact__lte=period.end)
    )


def _ga_days_on(date_expr):
    """Gestational age in days on ``date_expr``, from the EDD (NULL without one)."""
    return Value(PREGNANCY_LENGTH_DAYS) - DaysBetween(F("edd"), date_expr)


def _indicator(code, name, definition, numerator, denominator, sources, *, excluded=None, notes="") -> dict:
    return {
        "code": code,
        "name": name,
        "computable": True,
        "definition": definition,
        "numerator": numerator,
        "denominator": denominator,
        "percent": percent(numerator, denominator),
        "excluded": excluded or {},
        "sources": sources,
        "notes": notes,
    }


def build_anc_indicators(scope: ReportScope, period: Period) -> dict:
    today = timezone.localtime(timezone.now(), period.tz).date()
    cohort = _first_contact_cohort(scope, period)

    # 1. First contact at 12 weeks or less: GA(first contact) <= 84 days.
    #    280 - (edd - first) <= 84  <=>  first <= edd - 196 days.
    first_ok_days = PREGNANCY_LENGTH_DAYS - FIRST_CONTACT_MAX_WEEKS * 7
    third_trimester_offset = PREGNANCY_LENGTH_DAYS - T3_FIRST_WEEK * 7  # EDD - 84 days = 28+0

    bp_in_t3 = VitalReading.objects.filter(
        pregnancy=OuterRef("pk"),
        systolic_bp__isnull=False,
        diastolic_bp__isnull=False,
        recorded_at__date__gte=OuterRef("t3_start"),
        recorded_at__date__lte=OuterRef("care_end"),
    )
    any_hb = VitalReading.objects.filter(pregnancy=OuterRef("pk"), hemoglobin__isnull=False)
    first_hb = VitalReading.objects.filter(pregnancy=OuterRef("pk"), hemoglobin__isnull=False).order_by("recorded_at")
    annotated = cohort.annotate(
        t3_start=ExpressionWrapper(F("edd") - timedelta(days=third_trimester_offset), output_field=DateField()),
        care_end=Least(F("outcome_date"), Value(today, output_field=DateField())),
        has_bp_t3=Exists(bp_in_t3),
        has_hb=Exists(any_hb),
        first_hb=Subquery(first_hb.values("hemoglobin")[:1], output_field=DecimalField()),
        first_hb_day=Subquery(
            first_hb.annotate(day=TruncDate("recorded_at", tzinfo=period.tz)).values("day")[:1],
            output_field=DateField(),
        ),
    ).annotate(
        first_hb_ga=_ga_days_on(F("first_hb_day")),
        # WHO-HB24 Table 3: trimester 2 (14+0 to 27+6) has its own line; no EDD
        # uses 11.0, the more sensitive line (as the safety net does).
        hb_cutoff=Case(
            When(
                edd__isnull=False,
                first_hb_ga__gte=T2_FIRST_WEEK * 7,
                first_hb_ga__lt=T3_FIRST_WEEK * 7,
                then=Value(Decimal(str(HB_T2_NORMAL_MIN))),
            ),
            default=Value(Decimal(str(HB_T1_T3_NORMAL_MIN))),
            output_field=DecimalField(max_digits=4, decimal_places=1),
        ),
        t3_reached=Case(
            When(edd__isnull=True, then=Value(0)),
            When(t3_start__lte=F("care_end"), then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        ),
    )
    counts = annotated.aggregate(
        cohort=Count("pk"),
        no_edd=Count("pk", filter=Q(edd__isnull=True)),
        first_ok=Count(
            "pk",
            filter=Q(
                edd__isnull=False,
                first_contact__lte=ExpressionWrapper(
                    F("edd") - timedelta(days=first_ok_days), output_field=DateField()
                ),
            ),
        ),
        reached_t3=Count("pk", filter=Q(t3_reached=1)),
        bp_t3=Count("pk", filter=Q(t3_reached=1, has_bp_t3=True)),
        hb=Count("pk", filter=Q(has_hb=True)),
        anaemic=Count("pk", filter=Q(has_hb=True, first_hb__lt=F("hb_cutoff"))),
        severe=Count("pk", filter=Q(has_hb=True, first_hb__lt=Decimal(str(HB_SEVERE)))),
    )
    with_edd = counts["cohort"] - counts["no_edd"]
    computable = [
        _indicator(
            "first_contact_by_12_weeks",
            "First ANC contact at 12 weeks or less",
            "Pregnancies whose first contact here was at a gestational age of 12+0 weeks or less, over "
            "pregnancies with a first contact in the period and a known EDD.",
            counts["first_ok"],
            with_edd,
            ["WHO-ANC16", "WHO-SMART-ANC"],
            excluded={"no_edd": counts["no_edd"]},
            notes="Measures the first contact at this hospital; a mother seen earlier elsewhere counts late. "
            "A mother transferred in keeps the day her pregnancy was first opened.",
        ),
        _indicator(
            "bp_third_trimester",
            "Blood pressure measured at least once in the third trimester",
            "Pregnancies with at least one reading carrying systolic and diastolic pressure on or after "
            "28+0 weeks (until the outcome or today), over cohort pregnancies that reached 28+0 weeks while "
            "under care here.",
            counts["bp_t3"],
            counts["reached_t3"],
            ["LATTOF-2020"],
            excluded={"no_edd": counts["no_edd"], "not_yet_28_weeks": with_edd - counts["reached_t3"]},
            notes="Band and staff readings both count as a measurement.",
        ),
        _indicator(
            "hb_measured",
            "Haemoglobin measured during pregnancy",
            "Cohort pregnancies with at least one haemoglobin value recorded, over the cohort.",
            counts["hb"],
            counts["cohort"],
            ["WHO-ANC16"],
            notes="Onboarding has required a first-visit haemoglobin since Phase 3 (D20), so a value below "
            "100 % points at records opened before that rule or by another path.",
        ),
        _indicator(
            "anaemia_at_first_hb",
            "Anaemia at the first haemoglobin",
            "Cohort pregnancies whose first recorded haemoglobin was below the WHO 2024 pregnancy cut-off for "
            "its trimester (< 11.0 g/dL in trimesters 1 and 3, < 10.5 g/dL in trimester 2; 11.0 when the EDD "
            "is unknown), over cohort pregnancies with a haemoglobin.",
            counts["anaemic"],
            counts["hb"],
            ["WHO-HB24"],
            notes=f"Severe anaemia (< {HB_SEVERE} g/dL) at the first value: {counts['severe']}. No altitude or "
            "smoking adjustment.",
        )
        | {"severe": counts["severe"]},
    ]
    return {
        "period": {"from": period.start, "to": period.end, "timezone": str(period.tz)},
        "scope": {"location_ids": scope.as_json()},
        "generated_at": timezone.now(),
        "cohort": {
            "definition": "Pregnancies at this hospital whose first contact (the day the pregnancy was opened "
            "here, or an earlier staff-entered reading) fell in the period.",
            "pregnancies": counts["cohort"],
            "without_edd": counts["no_edd"],
        },
        "indicators": computable,
        "not_computable": [dict(item, computable=False) for item in NOT_COMPUTABLE],
        "sources": SOURCES,
        "notes": [
            "Facility-based proportions over the pregnancies this hospital holds, not population coverage.",
            "Thresholds and definitions are taken from the named sources; not reviewed by an obstetrician.",
        ],
    }
