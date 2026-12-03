"""MC-041: the clinician's population insight -- a short paragraph about
trends across *their own* patients (the pregnancies where they are the
provider, nurse or care manager), cached once per day.

What leaves the server: only ``population_stats`` -- counts, medians and
rates over the clinician's patients. No name, MRN, date of birth, phone,
identifier, free text, date of an individual event or any per-patient row is
ever in it (``tests/test_population_insight.py`` checks the prompt). The AI
writes from those numbers alone; without a key, or when the call fails, the
same numbers are written out as a plain-statistics paragraph instead (the
existing best-effort convention of ``core.ai``).

Staff-only, like the patient AI summary.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta

from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone

from momcare_platform.core.ai import services as ai_services
from momcare_platform.core.ai.models import AIUsageEvent
from momcare_platform.core.ai.usage import ai_usage
from momcare_platform.core.common.gating import feature_enabled
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.adherence.models import MedicationMissedFlag
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.appointments.models import Appointment
from momcare_platform.modules.pregnancy.labs.models import LabReview
from momcare_platform.modules.pregnancy.reports.aggregates import (
    Percentile,
    alert_clock_start,
    minutes,
    seconds_between,
)
from momcare_platform.modules.pregnancy.reports.executive import current_risk_distribution
from momcare_platform.modules.pregnancy.reports.models import PopulationInsight
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment, VitalReading

logger = logging.getLogger(__name__)

MAX_WORDS = 120
T2_DAYS_TO_EDD = 182  # 280 - 14*7: the second trimester starts at 14+0 weeks
T3_DAYS_TO_EDD = 84  # 280 - 28*7: the third trimester starts at 28+0 weeks


def my_pregnancies(user):
    """The clinician's own active pregnancies, at their own hospital."""
    staff = getattr(user, "staff", None)
    if staff is None or user.organization_id is None:
        return Pregnancy.objects.none()
    return Pregnancy.objects.filter(
        patient__location__organization_id=user.organization_id,
        status=Pregnancy.STATUS_ACTIVE,
        patient__is_active=True,
    ).filter(Q(provider=staff) | Q(nurse=staff) | Q(care_manager=staff))


def population_stats(user, *, now=None) -> dict:
    now = now or timezone.now()
    today = now.date()
    week_ago, month_ago = now - timedelta(days=7), now - timedelta(days=30)
    mine = my_pregnancies(user)
    org_id = user.organization_id

    recent_reading = VitalReading.objects.filter(pregnancy=OuterRef("pk"), recorded_at__gte=week_ago)
    base = mine.aggregate(
        patients=Count("pk"),
        no_edd=Count("pk", filter=Q(edd__isnull=True)),
        third=Count("pk", filter=Q(edd__lte=today + timedelta(days=T3_DAYS_TO_EDD))),
        second=Count(
            "pk",
            filter=Q(edd__gt=today + timedelta(days=T3_DAYS_TO_EDD), edd__lte=today + timedelta(days=T2_DAYS_TO_EDD)),
        ),
        first=Count("pk", filter=Q(edd__gt=today + timedelta(days=T2_DAYS_TO_EDD))),
    )
    no_recent = mine.annotate(recent=Exists(recent_reading)).filter(recent=False).count()

    assessments = RiskAssessment.objects.filter(
        pregnancy__in=mine, reading__recorded_at__gte=week_ago, level_changed=True
    ).aggregate(
        to_high=Count("pk", filter=Q(final_risk_level=RiskAssessment.LEVEL_HIGH)),
        to_medium=Count("pk", filter=Q(final_risk_level=RiskAssessment.LEVEL_MEDIUM)),
        to_low=Count("pk", filter=Q(final_risk_level=RiskAssessment.LEVEL_LOW)),
    )
    alerts = Alert.objects.filter(pregnancy__in=mine)
    alerts_week = alerts.filter(raised_at__gte=week_ago).aggregate(
        total=Count("pk"),
        high=Count("pk", filter=Q(level=Alert.LEVEL_HIGH)),
        medium=Count("pk", filter=Q(level=Alert.LEVEL_MEDIUM)),
        **{code: Count("pk", filter=Q(source=code)) for code, _ in Alert.SOURCE_CHOICES},
    )
    ack = (
        alerts.filter(raised_at__gte=month_ago, acknowledged_at__isnull=False)
        .annotate(seconds=seconds_between("acknowledged_at", alert_clock_start()))
        .aggregate(median=Percentile("seconds", 0.5), n=Count("pk"))
    )
    appointments = Appointment.objects.filter(organization_id=org_id, pregnancy__in=mine)
    return {
        "patients": base["patients"],
        "by_trimester": {
            "first": base["first"],
            "second": base["second"],
            "third": base["third"],
            "unknown": base["no_edd"],
        },
        "current_risk": current_risk_distribution(mine),
        "risk_changes_last_7_days": assessments,
        "alerts_last_7_days": {
            "total": alerts_week["total"],
            "high": alerts_week["high"],
            "medium": alerts_week["medium"],
            "by_source": {code: alerts_week[code] for code, _ in Alert.SOURCE_CHOICES},
        },
        "open_alerts_unacknowledged_now": alerts.filter(status=Alert.STATUS_OPEN).count(),
        "median_minutes_to_acknowledge_last_30_days": minutes(ack["median"]),
        "patients_without_a_reading_last_7_days": no_recent,
        "missed_medicine_flags_open": MedicationMissedFlag.objects.filter(
            organization_id=org_id, pregnancy__in=mine, cleared_at__isnull=True
        ).count(),
        "appointments_next_7_days": appointments.filter(
            status=Appointment.STATUS_BOOKED, starts_at__gte=now, starts_at__lt=now + timedelta(days=7)
        ).count(),
        "no_shows_last_30_days": appointments.filter(
            status=Appointment.STATUS_NO_SHOW, starts_at__gte=month_ago
        ).count(),
        "lab_reviews_pending": LabReview.objects.filter(
            organization_id=org_id, pregnancy__in=mine, status=LabReview.STATUS_PENDING
        ).count(),
    }


PROMPT = """You write a short population overview for a maternity clinician about the patients on their own care team. You are given only aggregate counts (no individual patients). Write at most {max_words} words in plain sentences:
- describe the overall picture and the most notable trends or workload in these numbers;
- point to which worklist deserves attention first (for example high-risk patients, unacknowledged alerts, patients without recent readings, missed medicines, pending lab reviews);
- use only the numbers given, never invent a number, never diagnose, never give treatment advice;
- if the clinician has no patients, say so in one sentence.

Counts (JSON):
{stats}"""


def build_prompt(stats: dict) -> str:
    return PROMPT.format(max_words=MAX_WORDS, stats=json.dumps(stats, indent=1, sort_keys=True))


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def statistics_paragraph(stats: dict) -> str:
    """The fallback: the same numbers, written out without any AI."""
    if not stats["patients"]:
        return "You have no active patients on your care team today."
    risk = stats["current_risk"]
    trimester = stats["by_trimester"]
    alerts = stats["alerts_last_7_days"]
    parts = [
        f"You have {_plural(stats['patients'], 'active patient')} on your care team "
        f"({trimester['first']} in the first trimester, {trimester['second']} in the second, "
        f"{trimester['third']} in the third, {trimester['unknown']} without a due date).",
        f"Current risk: {risk['high']} high, {risk['medium']} medium, {risk['low']} low, "
        f"{risk['not_assessed']} not yet assessed.",
        f"In the last 7 days {_plural(alerts['total'], 'alert')} were raised ({alerts['high']} high); "
        f"{stats['open_alerts_unacknowledged_now']} open now without acknowledgement.",
        f"{_plural(stats['patients_without_a_reading_last_7_days'], 'patient')} had no reading in the last 7 days; "
        f"{stats['missed_medicine_flags_open']} missed-medicine flags are open and "
        f"{_plural(stats['lab_reviews_pending'], 'lab review')} pending.",
    ]
    if stats["median_minutes_to_acknowledge_last_30_days"] is not None:
        parts.append(
            f"Median time to acknowledge an alert over 30 days: "
            f"{stats['median_minutes_to_acknowledge_last_30_days']} minutes."
        )
    return " ".join(parts)


def generate_insight(insight: PopulationInsight) -> PopulationInsight:
    """Fill a pending insight. Never raises: the statistics paragraph is the
    floor whatever happens to the AI call."""
    if insight.status == PopulationInsight.STATUS_READY:
        return insight
    stats = population_stats(insight.user)
    content, source, model = None, PopulationInsight.SOURCE_STATISTICS, ""
    # Phase 16: switched off for her hospital -> the plain statistics paragraph, no AI call.
    if stats["patients"] and feature_enabled("population_insight", insight.user.organization_id):
        try:
            config = ai_services.get_ai_config()
            with ai_usage(AIUsageEvent.FEATURE_POPULATION_INSIGHT, organization_id=insight.user.organization_id):
                content = ai_services.generate_with_retries(
                    build_prompt(stats), model=config.current_model, max_tokens=MAX_WORDS * 2 + 100
                )
            model = config.current_model
        except Exception:
            logger.exception("Population insight AI call failed")
            content = None
    if content and content.strip():
        source = PopulationInsight.SOURCE_AI
        content = content.strip()
    else:
        content, model = statistics_paragraph(stats), ""
    insight.stats = stats
    insight.content = content
    insight.source = source
    insight.model_used = model
    insight.status = PopulationInsight.STATUS_READY
    insight.generated_at = timezone.now()
    insight.save()
    return insight
