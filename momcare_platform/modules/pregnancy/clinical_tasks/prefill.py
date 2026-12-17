"""The handover prefill: who the next shift must know about (Phase 17, design C7).

**Deterministic, not AI.** The patients of one branch with an active pregnancy
and at least one of: a live alert, a High current risk, an open task, an
overdue WHO contact. For each, the facts are pre-written into SBAR form from
what the record already says -- the clinician edits, adds the recommendation
and submits. A fixed number of queries whatever the branch size (tested).
"""

from __future__ import annotations

from datetime import date

from django.db.models import Case, Exists, F, OuterRef, Prefetch, Q, Subquery, Value, When
from django.utils import timezone

from momcare_platform.core.common.obstetrics import calculate_gestational_age
from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.organization.features import is_enabled
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.alerts.models import Alert, _net_reason_text
from momcare_platform.modules.pregnancy.clinical_tasks.models import ClinicalTask
from momcare_platform.modules.pregnancy.clinical_tasks.services import MAX_HANDOVER_ITEMS, visible_tasks
from momcare_platform.modules.pregnancy.reminders.catalogue import FACTOR_LABELS
from momcare_platform.modules.pregnancy.visits import schedule
from momcare_platform.modules.pregnancy.visits import services as visit_services
from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment

_LEVEL_WORD = {"high": "High", "medium": "Medium", "low": "Low"}


def _latest(field: str):
    """The standing assessment (latest reading in clinical time, as
    ``vitals.services.current_risk``), one column of it, as a subquery."""
    return Subquery(
        RiskAssessment.objects.filter(pregnancy=OuterRef("pk"))
        .order_by(F("reading__recorded_at").desc(nulls_last=True), "-assessed_at")
        .values(field)[:1]
    )


def _when(value) -> str:
    return f"{timezone.localtime(value):%d %b %H:%M}"


def _situation(alerts, overdue_row) -> str:
    parts = []
    for alert in sorted(alerts, key=lambda a: 0 if a.level == Alert.LEVEL_HIGH else 1):
        why = "; ".join(alert.reasons) or alert.reason_text or "see the alert"
        parts.append(
            f"Live {_LEVEL_WORD.get(alert.level, alert.level)} {alert.get_source_display().lower()} alert "
            f"({alert.get_status_display().lower()}, tier {alert.tier}) since {_when(alert.raised_at)}: {why}."
        )
    if overdue_row is not None:
        parts.append(f"WHO contact {overdue_row['number']} (around {overdue_row['target_week']} weeks) is overdue.")
    return " ".join(parts)


def _background(pregnancy, today: date) -> str:
    # Frozen at a recorded birth (Phase 18): not "42w gestation" a week after it.
    age = calculate_gestational_age(pregnancy.edd, pregnancy.delivered_on or today) if pregnancy.edd else None
    parts = [f"{age} gestation." if age else "Gestational age unknown (no EDD)."]
    if pregnancy.gravida is not None:
        para = f" P{pregnancy.para}" if pregnancy.para is not None else ""
        parts.append(f"G{pregnancy.gravida}{para}.")
    present = pregnancy.present_factors
    if present:
        labels = [FACTOR_LABELS.get(f, f.replace("_", " ")) for f in present]
        parts.append("History: " + ", ".join(labels) + ".")
    return " ".join(parts)


def _assessment(assessment) -> str:
    if assessment is None:
        return "No risk assessment yet."
    reasons = [_net_reason_text(r) for r in (assessment.safety_net_reasons or [])]
    text = f"Current risk {_LEVEL_WORD.get(assessment.final_risk_level, assessment.final_risk_level)}"
    text += f" (assessed {_when(assessment.assessed_at)})"
    return text + (": " + "; ".join(reasons) + "." if reasons else ".")


def _recommendation(tasks) -> str:
    if not tasks:
        return ""
    parts = []
    for task in tasks:
        due = f", due {_when(task.due_at)}" if task.due_at else ""
        parts.append(f"{task.title} ({task.get_priority_display().lower()}{due})")
    return "Open tasks: " + "; ".join(parts) + "."


def _open_tasks(organization_id, user):
    """Open tasks the caller may see: a nurse of branch A was shown the title of
    a branch-B task that /api/tasks/{id}/ answers 404 for (Phase 17 reach)."""
    tasks = ClinicalTask.objects.filter(organization_id=organization_id, status=ClinicalTask.STATUS_OPEN)
    return visible_tasks(tasks, user) if user is not None else tasks


def handover_prefill(location, *, user=None, today: date | None = None) -> dict:
    """In the branch's zone: its "today" and every time it quotes (an alert
    "since 04:00" was 09:00 on the ward's clock)."""
    with timezone.override(resolve_location_tz(location)):
        return _handover_prefill(location, user=user, today=today)


def _handover_prefill(location, *, user=None, today: date | None = None) -> dict:
    today = today or timezone.localdate()
    organization_id = location.organization_id
    base = Pregnancy.objects.filter(
        status=Pregnancy.STATUS_ACTIVE,
        patient__location=location,
        patient__organization_id=organization_id,
        patient__is_active=True,
    )
    live = Alert.objects.filter(pregnancy=OuterRef("pk"), status__in=Alert.LIVE_STATUSES)
    live_high = live.filter(level=Alert.LEVEL_HIGH)
    open_task = _open_tasks(organization_id, user).filter(patient=OuterRef("patient"))
    contacts_on = is_enabled("antenatal_visits", organization_id)
    candidate = Q(_live=True) | Q(_level=RiskAssessment.LEVEL_HIGH) | Q(_open_task=True)
    if contacts_on:
        overdue = visit_services.pregnancies_with_overdue_contact(base, today=today).values("pk")
        candidate |= Q(pk__in=Subquery(overdue))
    pregnancies = list(
        base.annotate(
            _live=Exists(live),
            _live_high=Exists(live_high),
            _level=_latest("final_risk_level"),
            _assessment_id=_latest("id"),
            _open_task=Exists(open_task),
        )
        .filter(candidate)
        # Phase 18: the ANC schedule ends at a recorded birth (one join).
        .select_related("patient", "birth_record")
        .prefetch_related(
            Prefetch(
                "alerts",
                queryset=Alert.objects.filter(status__in=Alert.LIVE_STATUSES)
                .select_related("assessment")
                .order_by("raised_at"),
                to_attr="live_alerts",
            ),
            Prefetch(
                "clinical_visits",
                queryset=ClinicalVisit.objects.filter(kind=ClinicalVisit.KIND_ANC).order_by("visited_at", "id"),
                to_attr="anc_visit_rows",
            ),
        )
        # The sickest first IN THE DATABASE, before the cut (review batch 47):
        # cut by name, a High-alert woman whose name sorts late was left out.
        .order_by(
            F("_live_high").desc(),
            Case(When(_level=RiskAssessment.LEVEL_HIGH, then=Value(0)), default=Value(1)),
            "patient__first_name",
            "patient__last_name",
            "pk",
        )[: MAX_HANDOVER_ITEMS + 1]
    )
    truncated = len(pregnancies) > MAX_HANDOVER_ITEMS
    pregnancies = pregnancies[:MAX_HANDOVER_ITEMS]
    assessments = {
        a.pk: a
        for a in RiskAssessment.objects.filter(pk__in=[p._assessment_id for p in pregnancies if p._assessment_id])
    }
    tasks_by_patient: dict = {}
    for task in (
        _open_tasks(organization_id, user)
        .filter(patient_id__in=[p.patient_id for p in pregnancies])
        .order_by("due_at", "created_at")
    ):
        tasks_by_patient.setdefault(task.patient_id, []).append(task)

    items = []
    for pregnancy in pregnancies:
        live_alerts: list[Alert] = pregnancy.live_alerts  # type: ignore[assignment]
        overdue_row = None
        if contacts_on:
            rows = visit_services.contact_rows(pregnancy, pregnancy.anc_visit_rows, today=today)
            overdue_row = next((row for row in rows if row["status"] == schedule.OVERDUE), None)
        tasks = tasks_by_patient.get(pregnancy.patient_id, [])
        assessment = assessments.get(pregnancy._assessment_id)
        reasons = []
        if live_alerts:
            reasons.append("live_alert")
        if pregnancy._level == RiskAssessment.LEVEL_HIGH:
            reasons.append("high_risk")
        if tasks:
            reasons.append("open_task")
        if overdue_row is not None:
            reasons.append("overdue_contact")
        patient = pregnancy.patient
        items.append(
            {
                "patient": {"id": str(patient.pk), "name": patient.full_name, "mrn": patient.mrn},
                "pregnancy_id": str(pregnancy.pk),
                "why": reasons,
                "situation": _situation(live_alerts, overdue_row),
                "background": _background(pregnancy, today),
                "assessment": _assessment(assessment),
                "recommendation": _recommendation(tasks),
                "task_ids": [str(t.pk) for t in tasks],
                "live_alerts": [
                    {"id": str(a.pk), "level": a.level, "source": a.source, "tier": a.tier, "status": a.status}
                    for a in live_alerts
                ],
                "current_risk_level": pregnancy._level,
            }
        )
    # The sickest first: a live High alert, then a High risk, then the rest.
    items.sort(
        key=lambda i: (
            0 if any(a["level"] == "high" for a in i["live_alerts"]) else 1,
            0 if i["current_risk_level"] == RiskAssessment.LEVEL_HIGH else 1,
        )
    )
    return {
        "location": {"id": str(location.pk), "name": location.name},
        "generated_at": timezone.now(),
        "items": items,
        "truncated": truncated,
        "rule": "Patients of this branch with an active pregnancy and a live alert, a High current risk, an open "
        "task or an overdue WHO contact. Pre-written from the record (not AI); edit before submitting.",
    }
