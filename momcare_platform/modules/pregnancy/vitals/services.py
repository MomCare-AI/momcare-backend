"""Device assignment, risk scoring, and reading statistics."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Avg, Count, F, Max, Min, Q
from django.utils import timezone
from rest_framework import serializers

from momcare_model import clinical_categories, safety_net
from momcare_model.statistics import allocate_percentages, round_metric_value
from momcare_platform.core.common.ordering import NEWEST_FIRST
from momcare_platform.core.locations.models import Location
from momcare_platform.core.monitoring.services import month_bounds
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceEvent, RiskAssessment, VitalReading


class MonitoringError(Exception):
    """Raised when a monitoring operation cannot proceed; message is user-safe."""


@transaction.atomic
def assign_device(*, device: Device, pregnancy, acquisition: str = "") -> Device:
    """Put a band on a wrist.

    Assignment is what lets an incoming reading resolve to a patient — the
    device reports its own serial, not whose it is.
    """
    if device.status == Device.STATUS_ASSIGNED and device.assigned_pregnancy_id != pregnancy.id:
        raise MonitoringError("This device is already assigned to another patient.")
    hospital_id = pregnancy.patient.location.organization_id
    if device.owner_ngo_id is not None:
        # Phase 10A: an NGO band goes on a pregnancy only at the hospital it
        # is lent to, or on the mother it is lent to (her open loan; checked
        # by the caller, devices._ngo_band_on_loan_to).
        if device.ngo_status != Device.NGO_DEPLOYED:
            raise MonitoringError("This NGO band is not on loan.")
        if device.loaned_organization_id not in (None, hospital_id):
            raise MonitoringError("This device belongs to a different hospital.")
    elif device.organization_id != hospital_id:
        # Belt and braces: the API scopes the queryset, but a device crossing
        # hospitals would attach one hospital's readings to another's patient.
        raise MonitoringError("This device belongs to a different hospital.")
    if not pregnancy.is_active:
        raise MonitoringError("Monitoring can only be assigned to an active pregnancy.")

    existing = pregnancy.devices.filter(status=Device.STATUS_ASSIGNED).exclude(pk=device.pk).first()
    if existing:
        raise MonitoringError(
            f"This patient is already wearing device {existing.serial_number}.",
        )

    device.assigned_pregnancy = pregnancy
    device.status = Device.STATUS_ASSIGNED
    device.assigned_at = timezone.now()
    if acquisition:
        device.acquisition = acquisition
    device.save(update_fields=["assigned_pregnancy", "status", "assigned_at", "acquisition", "updated_at"])
    return device


@transaction.atomic
def unassign_device(*, device: Device, status: str = Device.STATUS_RETURNED) -> Device:
    """Take the band back. Readings already collected are never touched — they
    are observations of things that happened."""
    from contextlib import nullcontext  # noqa: PLC0415

    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

    device.assigned_pregnancy = None
    device.assigned_at = None
    # Her app's claim ends with the assignment (Phase 5): the next wearer pairs afresh.
    device.paired_at = None
    device.status = status
    # An NGO band lent to HER (no hospital owns or borrows it) is visible to her
    # hospital only through the wearer clause of the device policy, which the
    # new row (no pregnancy) fails: unpair, staff unassign and discharge all
    # answered 500 under production RLS (review batch 44). Narrow bypass on the
    # row the caller already reached, the mirror of how it was assigned.
    lent_to_her = (
        device.owner_ngo_id is not None and device.organization_id is None and device.loaned_organization_id is None
    )
    with bypass_rls() if lent_to_her else nullcontext():
        device.save(update_fields=["assigned_pregnancy", "assigned_at", "paired_at", "status", "updated_at"])
    # Her open notices (no data, low battery) end with her: left open, they
    # stopped the next wearer's own notices being opened at all.
    DeviceEvent.objects.filter(device=device, event_type__in=DeviceEvent.NOTICE_TYPES, resolved_at=None).update(
        resolved_at=timezone.now()
    )
    return device


# ── Carry-forward windows (Phase 3, decisions D7/D20) ────────────────────────
# Hemoglobin changes over weeks and is tested roughly monthly: the latest test
# counts until the next one (D7), within the same pregnancy.
# Glucose moves within hours. Builder's call (no source defines a validity):
# the latest value counts for 7 days, except a low one (< 70 mg/dL, ADA level 1
# hypoglycaemia), which is acute and is never carried past 24 hours. When the
# latest test is out of its window nothing is carried -- an older test it
# superseded is never dug up instead.
GLUCOSE_CARRY_WINDOW = timedelta(days=7)
GLUCOSE_LOW_CARRY_WINDOW = timedelta(hours=24)
GLUCOSE_LOW_LINE = Decimal("70")
CARRIED_FIELDS = ("hemoglobin", "blood_glucose")


def carried_value(pregnancy, reading: VitalReading, field: str) -> dict | None:
    """The value of ``field`` to use for ``reading`` when the reading itself
    has none: the latest earlier test inside its validity window, or None."""
    if getattr(reading, field) is not None:
        return None
    earlier = (
        VitalReading.objects.filter(pregnancy=pregnancy, recorded_at__lte=reading.recorded_at)
        .exclude(pk=reading.pk)
        .filter(**{f"{field}__isnull": False})
    )
    if field == "blood_glucose":
        earlier = earlier.filter(recorded_at__gte=reading.recorded_at - GLUCOSE_CARRY_WINDOW)
    prior = earlier.order_by(*NEWEST_FIRST).first()
    if prior is None:
        return None
    value = getattr(prior, field)
    if (
        field == "blood_glucose"
        and value < GLUCOSE_LOW_LINE
        and prior.recorded_at < reading.recorded_at - GLUCOSE_LOW_CARRY_WINDOW
    ):
        return None
    carried = {
        "value": float(value),
        "measured_at": prior.recorded_at.isoformat(),
        "reading_id": str(prior.pk),
    }
    if field == "blood_glucose":
        carried["glucose_context"] = prior.glucose_context or "unknown"
    return carried


def age_on(date_of_birth, on_date) -> int:
    years = on_date.year - date_of_birth.year
    if (on_date.month, on_date.day) < (date_of_birth.month, date_of_birth.day):
        years -= 1
    return years


def _age_input(patient, reading: VitalReading, on_date) -> dict:
    """Age for the model: from her date of birth (D20). The age typed into a
    reading is used only when no date of birth is on file, and that is
    recorded so the assessment says so."""
    if patient.date_of_birth:
        return {"value": age_on(patient.date_of_birth, on_date), "source": "date_of_birth"}
    if reading.age is not None:
        return {"value": int(reading.age), "source": "reading"}
    return {"value": None, "source": "missing"}


def standing_before(pregnancy, reading: VitalReading) -> RiskAssessment | None:
    """The assessment that stood just before ``reading`` in clinical time --
    the latest one whose reading was recorded at or before it. A late,
    backdated reading is compared with what stood at ITS moment, not with
    whatever happens to be newest."""
    return (
        pregnancy.risk_assessments.filter(reading__recorded_at__lte=reading.recorded_at)
        .order_by(F("reading__recorded_at").desc(), "-assessed_at")
        .first()
    )


def _final_source(model_level: str, net_level: str | None) -> str:
    if not net_level:
        return RiskAssessment.SOURCE_MODEL
    if not model_level:
        return RiskAssessment.SOURCE_SAFETY_NET
    if model_level == net_level:
        return RiskAssessment.SOURCE_BOTH
    return (
        RiskAssessment.SOURCE_MODEL
        if safety_net.SEVERITY[model_level] > safety_net.SEVERITY[net_level]
        else RiskAssessment.SOURCE_SAFETY_NET
    )


@transaction.atomic
def reassess_risk(pregnancy, reading: VitalReading | None = None) -> RiskAssessment | None:
    """Score one reading with the model and the guideline safety net.

    ``reading`` is the reading just saved (the post_save signal passes it), so
    a backdated or out-of-order reading gets its own row instead of the
    newest reading being scored twice. Called without one (re-score on
    demand), it scores the latest reading by ``recorded_at``.

    One ``RiskAssessment`` per reading, unconditionally (27 Sep 2026, kept by
    D17). Returns None, writing nothing, only when there is no reading, or
    neither the model nor the net had anything to judge.

    The fusion (Phase 3):

    - **Model**: ``momcare_model.predict()`` on the reading, with age from her
      date of birth and hemoglobin/glucose carried forward from the latest
      earlier test when this reading has none. Africa + Medium is shown as
      High, as before (``model_level``; ``risk_level`` keeps the raw answer).
    - **Safety net**: ``momcare_model.safety_net.evaluate()`` on the same
      values, against the effective data bounds (patient -> location ->
      organisation -> platform) and the trimester for hemoglobin.
    - **Final** = the higher of the two; ``final_source`` says which.
    - The confidence gate is unchanged: below the hospital's threshold sets
      ``flagged_for_review`` and never changes the final level. So does an
      input outside the model's training range (``inputs_used.model_out_of_range``,
      21 Dec 2026): there its confidence means nothing (Hb 25 came back
      "low" at 1.000).
    - The five display labels use her trimester and the glucose sample's
      timing, so they never read "Normal" over a value the net raised.
    - A missing value never makes a reading look Low: the net reports it in
      ``missing_metrics`` and ``completeness`` instead of guessing.

    Scoring and alerting are one transaction: an assessment saying "high"
    with no alert to match is a state this system must not be able to reach.
    """
    from momcare_model.config import FEATURE_COLS  # noqa: PLC0415
    from momcare_model.predict import predict  # noqa: PLC0415
    from momcare_platform.core.common.obstetrics import calculate_gestational_age  # noqa: PLC0415
    from momcare_platform.core.common.regions import REGION_AFRICA  # noqa: PLC0415
    from momcare_platform.core.patients.models import Patient  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.alerts import services as alert_services  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.vitals import bounds as bound_services  # noqa: PLC0415

    if reading is None:
        reading = latest_readings(pregnancy)
    if reading is None:
        return None

    patient = pregnancy.patient
    location = patient.location
    reading_date = timezone.localtime(reading.recorded_at, timezone=location.timezone).date()
    gestational_age = calculate_gestational_age(pregnancy.edd, reading_date)
    weeks = gestational_age.weeks if gestational_age else None

    carried = {field: c for field in CARRIED_FIELDS if (c := carried_value(pregnancy, reading, field))}
    age = _age_input(patient, reading, reading_date)

    vitals = {col: getattr(reading, col) for col in FEATURE_COLS}
    vitals["age"] = age["value"]
    for field, entry in carried.items():
        vitals[field] = Decimal(str(entry["value"]))

    net_values = {field: getattr(reading, field) for field in safety_net.EXPECTED_INPUTS}
    net_values["glucose_context"] = reading.glucose_context or None
    for field, entry in carried.items():
        net_values[field] = entry["value"]
        if field == "blood_glucose":
            net_values["glucose_context"] = entry["glucose_context"]

    effective = bound_services.effective_bounds(
        organization_id=location.organization_id,
        location_id=location.id,
        patient_id=patient.id,
        gestational_weeks=weeks,
    )
    snapshot = bound_services.bounds_for_scoring(effective)
    net = safety_net.evaluate(net_values, gestational_weeks=weeks, bounds=snapshot, carried_forward=carried)

    result = predict(vitals)
    if result is None and net["level"] is None:
        return None

    raw_level = result["risk_level"] if result else ""
    model_level = raw_level
    if pregnancy.region == REGION_AFRICA and raw_level == RiskAssessment.LEVEL_MEDIUM:
        model_level = RiskAssessment.LEVEL_HIGH

    final_risk_level = safety_net.max_level(model_level or None, net["level"])
    if final_risk_level is None:  # neither side could judge; never default to Low
        return None
    final_source = _final_source(model_level, net["level"])

    previous = standing_before(pregnancy, reading)
    previous_final_level = previous.final_risk_level if previous else ""
    level_changed = previous_final_level != final_risk_level

    confidence = None
    flagged_for_review = False
    out_of_range: list[str] = []
    if result is not None:
        threshold = location.organization.effective_confidence_threshold
        confidence = Decimal(str(round(result["confidence"], 3)))
        out_of_range = result["out_of_range"]
        flagged_for_review = confidence < threshold or bool(out_of_range)

    categories = clinical_categories.categorize(
        {**vitals, "glucose_context": net_values["glucose_context"]}, gestational_weeks=weeks
    )

    inputs_used = {
        "age": age,
        "gestational_weeks": weeks,
        "model_out_of_range": out_of_range,
        **{
            field: (
                {**carried[field], "carried_forward": True}
                if field in carried
                else {
                    "value": None if getattr(reading, field) is None else float(getattr(reading, field)),
                    "measured_at": reading.recorded_at.isoformat(),
                    "reading_id": str(reading.pk),
                    "carried_forward": False,
                }
            )
            for field in CARRIED_FIELDS
            if field in carried or getattr(reading, field) is not None
        },
    }

    assessment = RiskAssessment.objects.create(
        pregnancy=pregnancy,
        reading=reading,
        risk_level=raw_level,
        model_level=model_level,
        safety_net_level=net["level"] or "",
        safety_net_reasons=net["reasons"],
        safety_net_metrics=net["metrics"],
        final_risk_level=final_risk_level,
        final_source=final_source,
        bounds_snapshot=snapshot,
        completeness=net["completeness"],
        missing_metrics=net["missing"],
        inputs_used=inputs_used,
        previous_risk_level=previous_final_level,
        level_changed=level_changed,
        confidence=confidence,
        flagged_for_review=flagged_for_review,
        **categories,
    )

    if level_changed:
        Patient.objects.filter(pk=patient.pk).filter(
            Q(last_risk_change_at__isnull=True) | Q(last_risk_change_at__lt=reading.recorded_at),
        ).update(last_risk_change_at=reading.recorded_at)

    alert_services.sync_alert_for(assessment)

    return assessment


def current_risk(pregnancy) -> RiskAssessment | None:
    """The standing judgement: the assessment of the latest reading in
    clinical time (``recorded_at``), newest score first -- not simply the
    newest row, which for a late, backdated reading would be an old moment."""
    return pregnancy.risk_assessments.order_by(
        F("reading__recorded_at").desc(nulls_last=True),
        "-assessed_at",
    ).first()


# ── Recording a staff reading (the one manual path) ─────────────────────────


def record_manual_reading(pregnancy, data: dict, *, by) -> tuple[VitalReading, dict]:
    """Save one staff-entered reading and say what it did to her risk.

    The body of ``POST /api/pregnancies/{id}/readings/`` since Phase 16, moved
    here unchanged so the antenatal visit (design C2) records its vitals
    through exactly the same code: creating the reading fires the
    ``post_save`` signal that scores it (``reassess_risk``) and syncs alerts in
    the same transaction, for this path like any other. ``data`` is
    ``VitalReadingCreateSerializer.validated_data``. Returns the reading and
    the risk block the reading endpoint adds to its response.
    """
    # Captured before the write so the response can still say whether risk
    # changed, without this function being what triggers the check.
    previous_assessment = current_risk(pregnancy)

    reading = VitalReading.objects.create(
        pregnancy=pregnancy,
        age=data.get("age"),
        systolic_bp=data.get("systolic_bp"),
        diastolic_bp=data.get("diastolic_bp"),
        heart_rate=data.get("heart_rate"),
        body_temp_f=data.get("body_temp_f"),
        hemoglobin=data.get("hemoglobin"),
        blood_glucose=data.get("blood_glucose"),
        stress_score=data.get("stress_score"),
        phys_activity_score=data.get("phys_activity_score"),
        spo2=data.get("spo2"),
        respiratory_rate=data.get("respiratory_rate"),
        glucose_context=data.get("glucose_context", ""),
        source=data["source"],
        recorded_at=data.get("recorded_at") or timezone.now(),
        device=pregnancy.devices.filter(status=Device.STATUS_ASSIGNED).first(),
        recorded_by=by,
    )

    # The assessment written for THIS reading (Phase 3 scores the reading
    # just saved, so a backdated one has its own row too).
    assessment = reading.risk_assessments.order_by("-assessed_at").first()
    if assessment is not None and (previous_assessment is None or assessment.id != previous_assessment.id):
        risk_changed, risk_level = True, assessment.final_risk_level
    else:
        risk_changed, risk_level = False, None
    return reading, {
        "risk_changed": risk_changed,
        "risk_level": risk_level,
        "level_changed": bool(assessment and assessment.level_changed),
        "final_source": assessment.final_source if assessment else None,
        "safety_net_level": (assessment.safety_net_level or None) if assessment else None,
    }


# ── Patient-list roster filters ──────────────────────────────────────────────
# ``?workflow=risk_review``/``?workflow=low_confidence`` on GET /api/patients/,
# matching Neuro_RPM's own query-param-on-one-endpoint convention. Root on
# Patient (via the ``pregnancies__`` join), not Pregnancy directly, since the
# caller is always the patient list. Resolved from core.patients via
# importlib, never a static import -- core must not import modules.


def patients_needing_risk_review(patients):
    """Patients with a pending, actionable (Medium/High) assessment on their
    active pregnancy whose final level **changed** on that reading (D17): a
    run of identical Medium rows from band data is one review, not one per
    reading. Every row is still stored."""
    return patients.filter(
        pregnancies__status=Pregnancy.STATUS_ACTIVE,
        pregnancies__risk_assessments__review_status=RiskAssessment.REVIEW_PENDING,
        pregnancies__risk_assessments__level_changed=True,
        pregnancies__risk_assessments__final_risk_level__in=[RiskAssessment.LEVEL_MEDIUM, RiskAssessment.LEVEL_HIGH],
    ).distinct()


def patients_needing_low_confidence_review(patients):
    """Patients with a pending assessment the model itself was unsure about,
    on a reading where the final level changed -- the same D17 rule as the
    risk-review queue."""
    return patients.filter(
        pregnancies__status=Pregnancy.STATUS_ACTIVE,
        pregnancies__risk_assessments__review_status=RiskAssessment.REVIEW_PENDING,
        pregnancies__risk_assessments__level_changed=True,
        pregnancies__risk_assessments__flagged_for_review=True,
    ).distinct()


NOT_ASSESSED = "not_assessed"
_RISK_SEVERITY = [RiskAssessment.LEVEL_LOW, RiskAssessment.LEVEL_MEDIUM, RiskAssessment.LEVEL_HIGH]


def _empty_risk_buckets() -> dict:
    return {RiskAssessment.LEVEL_LOW: 0, RiskAssessment.LEVEL_MEDIUM: 0, RiskAssessment.LEVEL_HIGH: 0, NOT_ASSESSED: 0}


def risk_level_breakdown(patients) -> dict:
    """How many patients in ``patients`` sit at each risk level, counted two
    ways -- the dashboard's Risk column shows both, so its KPI does too:

    - ``latest``: each patient's most recent ``RiskAssessment`` on an active
      pregnancy (``final_risk_level``, the level actually acted on).
    - ``this_month``: each patient's most common level across the current
      **calendar month** (patient's own location timezone), ties broken
      toward the more severe level -- the same rule
      ``compute_month_risk_breakdown`` uses, so the two can never disagree.

    A patient with nothing to count (no active pregnancy, or no assessment
    yet / none this month) lands in ``not_assessed`` rather than being
    dropped or called Low, so the four buckets always sum to the number of
    patients passed in.
    """
    patient_ids = list(patients.order_by().values_list("pk", flat=True).distinct())
    latest = _empty_risk_buckets()
    this_month = _empty_risk_buckets()

    latest_levels = dict(
        RiskAssessment.objects.filter(
            pregnancy__patient_id__in=patient_ids,
            pregnancy__status=Pregnancy.STATUS_ACTIVE,
        )
        .order_by("pregnancy__patient_id", F("reading__recorded_at").desc(nulls_last=True), "-assessed_at")
        .distinct("pregnancy__patient_id")
        .values_list("pregnancy__patient_id", "final_risk_level"),
    )
    for patient_id in patient_ids:
        latest[latest_levels.get(patient_id, NOT_ASSESSED)] += 1

    month_levels: dict = {}
    for location in Location.objects.filter(pk__in=patients.order_by().values("location_id")):
        now_local = timezone.localtime(timezone.now(), timezone=location.timezone)
        start, end = month_bounds(year=now_local.year, month=now_local.month, tzinfo=location.timezone)
        rows = (
            RiskAssessment.objects.filter(
                pregnancy__patient_id__in=patients.filter(location=location).order_by().values("pk"),
                pregnancy__status=Pregnancy.STATUS_ACTIVE,
                assessed_at__gte=start,
                assessed_at__lte=end,
            )
            .order_by()
            .values_list("pregnancy__patient_id", "final_risk_level")
        )
        for patient_id, level in rows:
            month_levels.setdefault(patient_id, Counter())[level] += 1

    for patient_id in patient_ids:
        counts = month_levels.get(patient_id)
        if not counts:
            this_month[NOT_ASSESSED] += 1
            continue
        most_common = max(_RISK_SEVERITY, key=lambda level: (counts[level], _RISK_SEVERITY.index(level)))
        this_month[most_common] += 1

    return {"latest": latest, "this_month": this_month}


# ── Risk review workflow ─────────────────────────────────────────────────────
# Adapted from Neuro_RPM's Reading Review workflow (patients/services.py
# resolve_reading()/review_reading()/escalate_reading()) — same pending ->
# reviewed/escalated shape and the same "already resolved" guard, applied to
# RiskAssessment instead of PatientReading since MomCare's trigger is the
# trained model's confidence, not a configurable DataBound threshold (MomCare
# deliberately has no such rules engine — see MEMORY.md's "no rules engine"
# decision). Unlike Neuro_RPM, "escalated" here is still just a label — no
# Alert side effect — matching what Neuro_RPM's own escalate() actually does
# (nothing beyond the status), a deliberate choice confirmed with the user
# rather than an oversight.


def resolve_risk_review(assessment, *, new_status, confirmed_risk_level, actor) -> RiskAssessment:
    """Move a pending assessment that needs attention to reviewed or escalated.

    Only an assessment that is still Pending **and** worth attention (see
    ``RiskAssessment.needs_attention`` — actionable, flagged for low
    confidence, or both) can be resolved — the same condition the Risk
    Review Queue lists against, so nothing shown there ever dead-ends here.
    Broader than Neuro_RPM's own ``resolve_reading()`` guard (theirs has
    only one axis, out-of-range severity; MomCare has two independent
    signals — severity and model confidence — since only MomCare runs a
    real probabilistic model here). ``confirmed_risk_level`` is required on
    both actions, not optional the way Neuro_RPM's plain review/escalate
    are — MomCare's own deliberate rule (see ``VerifyRiskView``'s former
    docstring): there is no "just seen, not confirmed" state.
    """
    if not assessment.needs_attention:
        raise MonitoringError("Only an actionable or flagged assessment can be reviewed.")
    if assessment.review_status != RiskAssessment.REVIEW_PENDING:
        raise MonitoringError("This assessment has already been resolved.")

    assessment.confirmed_risk_level = confirmed_risk_level
    assessment.review_status = new_status
    assessment.verified_at = timezone.now()
    assessment.verified_by = actor
    assessment.save(
        update_fields=["confirmed_risk_level", "review_status", "verified_at", "verified_by"],
    )
    return assessment


def review_risk(assessment, *, confirmed_risk_level, actor=None) -> RiskAssessment:
    """Mark a pending assessment as reviewed — no further action needed."""
    return resolve_risk_review(
        assessment,
        new_status=RiskAssessment.REVIEW_REVIEWED,
        confirmed_risk_level=confirmed_risk_level,
        actor=actor,
    )


def escalate_risk(assessment, *, confirmed_risk_level, actor=None) -> RiskAssessment:
    """Mark a pending assessment as escalated — a triage label only, exactly
    matching what Neuro_RPM's own ``escalate_reading()`` does: no Alert side
    effect, no notification. MomCare's real escalation ladder (``Alert``/
    ``AlertEvent``) already runs independently of this field."""
    return resolve_risk_review(
        assessment,
        new_status=RiskAssessment.REVIEW_ESCALATED,
        confirmed_risk_level=confirmed_risk_level,
        actor=actor,
    )


@transaction.atomic
def bulk_resolve_risk_reviews(items, *, actor, queryset) -> list[RiskAssessment]:
    """Resolve many pending assessments, each to its own target status, in one
    atomic transaction — ported from Neuro_RPM's ``bulk_resolve_readings()``.

    ``items`` is an iterable of ``(assessment_id, new_status, confirmed_risk_level)``
    triples, ``new_status`` already resolved to ``RiskAssessment.REVIEW_REVIEWED``/
    ``REVIEW_ESCALATED``. An ``assessment_id`` repeated with the same status
    collapses to one write; repeated with a different status is an
    unresolvable conflict and raises before anything is looked up. Any
    failure (not pending, not actionable, or not found in ``queryset`` — the
    caller's own hospital/assignment-scoped access) rolls back every write
    this call made, matching Neuro_RPM's own all-or-nothing behaviour.
    """
    status_by_id: dict[str, str] = {}
    confirmed_by_id: dict[str, str] = {}
    ordered_ids: list[str] = []
    conflicting_ids: list[str] = []
    for assessment_id, new_status, confirmed_risk_level in items:
        aid = str(assessment_id)
        if aid not in status_by_id:
            status_by_id[aid] = new_status
            confirmed_by_id[aid] = confirmed_risk_level
            ordered_ids.append(aid)
        elif status_by_id[aid] != new_status:
            conflicting_ids.append(aid)

    if conflicting_ids:
        msg = [f"Assessment {aid} was given more than one target status." for aid in dict.fromkeys(conflicting_ids)]
        raise MonitoringError(" ".join(msg))

    assessments = list(queryset.filter(pk__in=ordered_ids))
    found_ids = {str(assessment.pk) for assessment in assessments}
    missing_ids = [aid for aid in ordered_ids if aid not in found_ids]
    if missing_ids:
        msg = [f"Assessment not found or not accessible: {aid}" for aid in missing_ids]
        raise MonitoringError(" ".join(msg))

    assessments_by_id = {str(assessment.pk): assessment for assessment in assessments}
    for aid in ordered_ids:
        resolve_risk_review(
            assessments_by_id[aid],
            new_status=status_by_id[aid],
            confirmed_risk_level=confirmed_by_id[aid],
            actor=actor,
        )
    return [assessments_by_id[aid] for aid in ordered_ids]


def latest_readings(pregnancy) -> VitalReading | None:
    """The most recent reading event for this pregnancy, or None if there isn't one.

    A reading event carries every vital known at that moment together (wide
    format), so there is exactly one "latest" — not one per type.

    Review batch 41: an empty band window (the band off her wrist: nothing
    usable in five minutes) is stored but never scored, so it is not her latest
    reading either -- before, her home and ``my-readings/latest`` showed an
    all-blank reading over her real one, a danger-sign snapshot froze nothing,
    and a staff re-score scored a moment nobody measured.
    """
    return (
        VitalReading.objects.filter(pregnancy=pregnancy)
        .exclude(window_quality=VitalReading.QUALITY_EMPTY)
        .order_by(*NEWEST_FIRST)
        .first()
    )


# ── Reading statistics & vitals summary ─────────────────────────────────────
# See docs/design/2026-09-25-reading-statistics-design.md. Adapted from
# Neuro_RPM's reading-statistics/vitals-summary features, simplified for
# VitalReading's flat, named-column schema (no per-type table split, so no
# weighted cross-table merge and no generic value_1..value_5 remapping).

# Day-count for each preset window, inclusive of today -- "2_days" means today
# and yesterday, not today plus 48 hours.
READING_PERIODS = {
    "2_days": 2,
    "1_week": 7,
    "1_month": 30,
    "3_months": 90,
    "6_months": 180,
    "1_year": 365,
}

# One vital-scoped group per selectable `reading_type` -- statistics are
# always scoped to exactly one group, never all 9 fields at once (averaging
# blood pressure together with glucose would not mean anything).
READING_TYPE_FIELDS = {
    "blood_pressure": ["systolic_bp", "diastolic_bp", "heart_rate"],
    "temperature": ["body_temp_f"],
    "blood_glucose": ["blood_glucose"],
    "hemoglobin": ["hemoglobin"],
    "wellness": ["stress_score", "phys_activity_score"],
}

# Which of the five clinical_categories functions apply to which reading_type.
# "wellness" has none -- no clinical bands are defined for stress/activity scores.
READING_TYPE_CATEGORIES = {
    "blood_pressure": ["bp_category", "heart_rate_category"],
    "temperature": ["temperature_category"],
    "blood_glucose": ["glucose_category"],
    "hemoglobin": ["hemoglobin_category"],
    "wellness": [],
}

# How to classify one raw row (a dict of field values) per category key --
# bp_category needs two fields from the same row, glucose its sample timing,
# and hemoglobin her gestational age at the reading (``_weeks``, the
# trimester's anaemia lines; None = unknown, the more sensitive lines).
_CATEGORY_CLASSIFIERS = {
    "bp_category": lambda row: clinical_categories.bp_category(row.get("systolic_bp"), row.get("diastolic_bp")),
    "heart_rate_category": lambda row: clinical_categories.heart_rate_category(row.get("heart_rate")),
    "temperature_category": lambda row: clinical_categories.temperature_category(row.get("body_temp_f")),
    "glucose_category": lambda row: clinical_categories.glucose_category(
        row.get("blood_glucose"), row.get("glucose_context")
    ),
    "hemoglobin_category": lambda row: clinical_categories.hemoglobin_category(
        row.get("hemoglobin"), row.get("_weeks")
    ),
}


def resolve_reading_period(code: str, tzinfo) -> tuple:
    """``(start, end)`` day-boundary bounds for a preset reading-statistics
    window, in the pregnancy's own location timezone -- inclusive of today.
    """
    if code not in READING_PERIODS:
        raise serializers.ValidationError({"period": [f"Must be one of: {', '.join(READING_PERIODS)}."]})
    now_local = timezone.localtime(timezone.now(), timezone=tzinfo)
    end = now_local.replace(hour=23, minute=59, second=59, microsecond=999999)
    start = (now_local - timedelta(days=READING_PERIODS[code] - 1)).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    return start, end


def resolve_custom_reading_range(start_date: str, end_date: str, tzinfo) -> tuple:
    """``(start, end)`` day-boundary bounds for a caller-given ``YYYY-MM-DD``
    range, inclusive both ends, in the pregnancy's own location timezone.
    """
    try:
        start_naive = datetime.strptime(start_date, "%Y-%m-%d")
        end_naive = datetime.strptime(end_date, "%Y-%m-%d")
    except (TypeError, ValueError) as exc:
        raise serializers.ValidationError(
            {"start_date": ["start_date and end_date must both be given as YYYY-MM-DD."]},
        ) from exc
    if start_naive > end_naive:
        raise serializers.ValidationError({"start_date": ["start_date must not be after end_date."]})

    start = timezone.make_aware(start_naive.replace(hour=0, minute=0, second=0, microsecond=0), tzinfo)
    end = timezone.make_aware(end_naive.replace(hour=23, minute=59, second=59, microsecond=999999), tzinfo)
    return start, end


def compute_reading_statistics(queryset, reading_type: str, *, weeks_at=None) -> dict:
    """Average/min/max/count plus category-percentage breakdown for exactly
    one ``reading_type`` group, over an already date-filtered ``queryset``.

    ``weeks_at(recorded_at) -> int | None`` gives her completed gestational
    weeks at a reading, for hemoglobin's trimester lines; without it every
    hemoglobin is labelled with the unknown-age (more sensitive) lines.

    Real DB aggregation (``.aggregate()``), not Neuro_RPM's Python-list
    approach -- that existed only to solve a multi-table field-remapping
    problem VitalReading's flat schema doesn't have.
    """
    if reading_type not in READING_TYPE_FIELDS:
        raise serializers.ValidationError({"reading_type": [f"Must be one of: {', '.join(READING_TYPE_FIELDS)}."]})
    fields = READING_TYPE_FIELDS[reading_type]

    annotations: dict[str, Avg | Min | Max | Count] = {}
    for field in fields:
        annotations[f"{field}__avg"] = Avg(field)
        annotations[f"{field}__min"] = Min(field)
        annotations[f"{field}__max"] = Max(field)
        annotations[f"{field}__count"] = Count(field)
    result = queryset.aggregate(**annotations)

    average: dict[str, float | int] = {}
    minimum: dict[str, float | int] = {}
    maximum: dict[str, float | int] = {}
    readings_count: dict[str, int] = {}
    for field in fields:
        count = result[f"{field}__count"]
        if not count:
            continue
        average[field] = round_metric_value(field, float(result[f"{field}__avg"]))
        minimum[field] = round_metric_value(field, float(result[f"{field}__min"]))
        maximum[field] = round_metric_value(field, float(result[f"{field}__max"]))
        readings_count[field] = count

    categories = {}
    category_keys = READING_TYPE_CATEGORIES[reading_type]
    if category_keys:
        rows = list(queryset.values(*fields, "glucose_context", "recorded_at"))
        for row in rows:
            row["_weeks"] = weeks_at(row["recorded_at"]) if weeks_at else None
        for category_key in category_keys:
            classify = _CATEGORY_CLASSIFIERS[category_key]
            tallied = Counter(classify(row) for row in rows)
            tallied.pop("", None)  # blank = that vital missing on that row
            total = sum(tallied.values())
            if not total:
                # No reading in the window carried this vital at all -- skip
                # the category rather than showing an all-zero band set,
                # matching Neuro_RPM's own "_compute_categories skips empty
                # counts" behavior.
                continue
            band_info = clinical_categories.CATEGORY_BANDS[category_key]
            band_counts = {band: tallied.get(band, 0) for band in band_info["bands"]}
            percentages = allocate_percentages(band_counts, total)
            categories[category_key] = {
                "guideline": band_info["guideline"],
                "bands": [
                    {"key": band, "count": band_counts[band], "percentage": percentages[band]}
                    for band in band_info["bands"]
                ],
            }

    return {
        "average": average,
        "min": minimum,
        "max": maximum,
        "readings_count": readings_count,
        "categories": categories,
    }


def readings_in_window(pregnancy, params) -> tuple:
    """``(readings, statistics)``: a pregnancy's readings narrowed by ``since`` / ``period`` /
    ``start_date``+``end_date`` (a custom range wins over a preset), and the statistics block when
    ``reading_type`` is given -- no separate flag, matching Neuro_RPM's own trigger.

    One place for the staff list and the patient's own list, so the two can never filter or
    average differently. Raises ``serializers.ValidationError`` (a 400 in the views).
    """
    readings = pregnancy.readings.all()
    tzinfo = pregnancy.patient.location.timezone

    since = params.get("since")
    if since:
        readings = readings.filter(recorded_at__gte=since)

    start_date = params.get("start_date")
    end_date = params.get("end_date")
    period = params.get("period")
    if start_date or end_date:
        start, end = resolve_custom_reading_range(start_date, end_date, tzinfo)
        readings = readings.filter(recorded_at__gte=start, recorded_at__lte=end)
    elif period:
        start, end = resolve_reading_period(period, tzinfo)
        readings = readings.filter(recorded_at__gte=start, recorded_at__lte=end)

    statistics: dict = {}
    reading_type = params.get("reading_type")
    if reading_type:
        from momcare_platform.core.common.obstetrics import calculate_gestational_age  # noqa: PLC0415

        def weeks_at(recorded_at):
            age = calculate_gestational_age(pregnancy.edd, timezone.localtime(recorded_at, timezone=tzinfo).date())
            return age.weeks if age else None

        statistics = compute_reading_statistics(readings, reading_type, weeks_at=weeks_at)
    return readings, statistics


# The vitals a rolling summary averages -- age/stress/activity excluded (age
# isn't a trend metric; stress/activity have no established clinical unit to
# summarize this way).
VITALS_SUMMARY_FIELDS = ["systolic_bp", "diastolic_bp", "heart_rate", "body_temp_f", "blood_glucose", "hemoglobin"]


def compute_vitals_summary(pregnancy) -> dict:
    """Rolling 30-day average across every vital, one aggregate query.

    ``null`` (``None``), never ``0`` or an omitted key, for a vital with no
    readings in the window -- a fabricated normal-looking value is worse
    than an honest gap, same rule ``LatestReadingsView`` already follows.
    """
    since = timezone.now() - timedelta(days=30)
    annotations = {f"{field}__avg": Avg(field) for field in VITALS_SUMMARY_FIELDS}
    result = VitalReading.objects.filter(pregnancy=pregnancy, recorded_at__gte=since).aggregate(**annotations)

    averages: dict[str, float | int | None] = {}
    for field in VITALS_SUMMARY_FIELDS:
        value = result[f"{field}__avg"]
        averages[field] = round_metric_value(field, float(value)) if value is not None else None
    return {
        "last_30_days_average": averages,
        "risk_this_month": compute_month_risk_breakdown(pregnancy),
    }


def compute_month_risk_breakdown(pregnancy) -> dict | None:
    """Percentage of Low/Medium/High among every ``RiskAssessment`` row this
    pregnancy has for the current **calendar month** (Jan/Feb/Mar, not a
    rolling 30-day window like the rest of this endpoint) -- explicitly
    requested to match, e.g., ``monitoring_seconds_this_month``'s own
    calendar-month convention rather than ``last_30_days_average``'s.

    Straightforward now that ``reassess_risk()`` writes one row per reading
    instead of one row per transition (see its own docstring) -- no need to
    reconstruct anything or re-run the model; this just tallies
    ``final_risk_level`` (the level actually acted on, not the model's raw
    answer) on rows already sitting in the table.

    ``None`` when there were no assessments in the month at all -- "never
    assessed this month" must not be confused with "assessed and found
    every reading Low", same "an honest gap beats a fabricated normal-looking
    value" rule ``compute_vitals_summary`` itself already follows.
    """
    tzinfo = pregnancy.patient.location.timezone
    now_local = timezone.localtime(timezone.now(), timezone=tzinfo)
    start, end = month_bounds(year=now_local.year, month=now_local.month, tzinfo=tzinfo)

    levels = pregnancy.risk_assessments.filter(assessed_at__gte=start, assessed_at__lte=end).values_list(
        "final_risk_level",
        flat=True,
    )
    return _month_breakdown_from_levels(levels)


def _month_breakdown_from_levels(levels) -> dict | None:
    """Shared by the single-pregnancy and the batch (patient list) paths, so
    a row, the Vitals Summary and the KPI can never round or tie-break
    differently. ``None`` when ``levels`` is empty."""
    counts = dict.fromkeys([RiskAssessment.LEVEL_LOW, RiskAssessment.LEVEL_MEDIUM, RiskAssessment.LEVEL_HIGH], 0)
    for level in levels:
        counts[level] += 1

    total = sum(counts.values())
    if not total:
        return None

    # On a tie, break toward the more severe level -- a month split evenly
    # between Low and High must never silently surface as "Low", which is
    # the wrong side to round a genuinely mixed month towards for a doctor
    # scanning for who needs attention. Severity order, not dict/insertion
    # order, decides ties.
    most_common = max(_RISK_SEVERITY, key=lambda level: (counts[level], _RISK_SEVERITY.index(level)))

    return {
        "counts": counts,
        "percentages": allocate_percentages(counts, total),
        "most_common": most_common,
        "total_count": total,
    }


def risk_this_month_for_pregnancies(pregnancies) -> dict:
    """``{pregnancy_id: breakdown or None}`` for a page of pregnancies in one
    query per location timezone, not one per row -- what the patient list
    needs for its monthly Risk column. Same shape and rules as
    ``compute_month_risk_breakdown``."""
    pregnancies = list(pregnancies)
    by_location: dict = {}
    for pregnancy in pregnancies:
        by_location.setdefault(pregnancy.patient.location, []).append(pregnancy.pk)

    levels: dict = {pregnancy.pk: [] for pregnancy in pregnancies}
    for location, pregnancy_ids in by_location.items():
        now_local = timezone.localtime(timezone.now(), timezone=location.timezone)
        start, end = month_bounds(year=now_local.year, month=now_local.month, tzinfo=location.timezone)
        rows = (
            RiskAssessment.objects.filter(pregnancy_id__in=pregnancy_ids, assessed_at__gte=start, assessed_at__lte=end)
            .order_by()
            .values_list("pregnancy_id", "final_risk_level")
        )
        for pregnancy_id, level in rows:
            levels[pregnancy_id].append(level)

    return {pregnancy_id: _month_breakdown_from_levels(rows) for pregnancy_id, rows in levels.items()}
