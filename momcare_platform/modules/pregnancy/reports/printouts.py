"""Printable antenatal card and discharge summary (Phase 18, design C9).

``request_printout`` records the ask and hands it to ``enqueue()`` (task
``reports.build_printout``, queue ``default``; inline without a broker);
``run_printout`` builds one PDF with ``core/common/pdf.py`` (DejaVu Sans, English
-- Urdu shaping is not supported, see the Phase 18 spike in the design doc) and
stores it through ``media.services.store_generated``: no patient on the asset,
private storage under a random key, out only by the 5-minute signed link, gone
after ``MOMCARE_PRINTOUT_HOURS``. It never raises: a failure is a ``failed``
printout with a reason.

Everything is read for the printout's own hospital and pregnancy, by id: the
worker runs under ``bypass_rls()``, so the filters are the security. Clinical
rules shown here (risk flags, schedules, weight-gain bands) carry "Not reviewed
by an obstetrician". The mental-health screenings are **never** printed (her
most sensitive answers do not travel on paper).
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common import retention
from momcare_platform.core.common.obstetrics import calculate_gestational_age, gestational_age_at_birth
from momcare_platform.core.common.ordering import NEWEST_FIRST
from momcare_platform.core.common.pdf import render_pdf
from momcare_platform.core.common.tasks import enqueue
from momcare_platform.core.common.timezones import resolve_location_tz
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.services import store_generated
from momcare_platform.core.patients.emergency_contacts import contacts_for
from momcare_platform.core.patients.risk_factors import risk_factors
from momcare_platform.modules.pregnancy.reports.models import PatientPrintout
from momcare_platform.modules.pregnancy.transfers.snapshot import mask_national_id

logger = logging.getLogger(__name__)

TITLES = {
    PatientPrintout.KIND_ANTENATAL_CARD: "Antenatal card",
    PatientPrintout.KIND_DISCHARGE_SUMMARY: "Discharge summary",
}
REVIEW_LINE = "Clinical rules on this page (schedules, flags, cut-offs) have not been reviewed by an obstetrician."


class PrintoutError(Exception):
    def __init__(self, message: str, *, code: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


def _day(value) -> str:
    return f"{value:%d %b %Y}" if value else "-"


def _when(value) -> str:
    return f"{timezone.localtime(value):%d %b %Y %H:%M}" if value else "-"


def _text(value) -> str:
    return "-" if value in (None, "") else str(value)


def _identity_lines(patient, pregnancy, organization) -> list[str]:
    return [
        f"Hospital: {organization.name}",
        f"Name: {patient.full_name}",
        f"Date of birth: {_day(patient.date_of_birth)}",
        f"National ID: {mask_national_id(patient.national_id) or '-'}",
        f"MRN: {_text(patient.mrn)}",
        f"Blood group: {_text(patient.blood_group)}",
        f"LMP: {_day(pregnancy.lmp)}    EDD: {_day(pregnancy.edd)} ({pregnancy.get_edd_source_display()})",
        f"Gravida: {_text(pregnancy.gravida)}    Para: {_text(pregnancy.para)}",
    ]


def _readings(pregnancy, organization_id):
    from momcare_platform.modules.pregnancy.vitals.models import VitalReading  # noqa: PLC0415

    return VitalReading.objects.filter(pregnancy=pregnancy, organization_id=organization_id)


def _latest_labs(pregnancy, organization_id) -> list[list[str]]:
    readings = _readings(pregnancy, organization_id)
    rows = []
    for field, label, unit in (("hemoglobin", "Haemoglobin", "g/dL"), ("blood_glucose", "Blood glucose", "mg/dL")):
        latest = readings.filter(**{f"{field}__isnull": False}).order_by(*NEWEST_FIRST).first()
        if latest is not None:
            rows.append([label, f"{getattr(latest, field)} {unit}", _when(latest.recorded_at), latest.source])
    return rows


def antenatal_card(printout: PatientPrintout) -> tuple[list[str], list]:
    from momcare_platform.modules.pregnancy.reminders import catalogue as reminder_catalogue  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.reminders.models import ClinicalReminderAction  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.visits import services as visit_services  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit  # noqa: PLC0415

    pregnancy, patient = printout.pregnancy, printout.patient
    organization_id = printout.organization_id
    factors = risk_factors(pregnancy)
    lines = _identity_lines(patient, pregnancy, printout.organization)
    # Today in the branch's zone (the card renders under timezone.override), like the
    # schedule rows below it; the model property counts the server's UTC day.
    age = (
        pregnancy.gestational_age
        if pregnancy.delivered_on
        else calculate_gestational_age(pregnancy.edd, timezone.localdate())
    )
    lines.append(
        f"Gestational age: {age if age else 'unknown'}"
        + (f" (at the birth, {_day(pregnancy.delivered_on)})" if pregnancy.delivered_on else " (today)")
    )
    present = factors.get("present") or []
    derived = [d for d in factors.get("derived") or [] if d]
    lines.append("History flags: " + (", ".join(f.replace("_", " ") for f in present + derived) or "none recorded"))
    unanswered = factors.get("unanswered") or []
    if unanswered:
        lines.append("Not yet asked: " + ", ".join(f.replace("_", " ") for f in unanswered))

    visits = list(
        ClinicalVisit.objects.filter(
            pregnancy=pregnancy, organization_id=organization_id, kind=ClinicalVisit.KIND_ANC
        ).order_by("visited_at")
    )
    readings = {r.pk: r for r in _readings(pregnancy, organization_id).filter(pk__in=[v.reading_id for v in visits])}
    visit_rows = []
    for visit in visits:
        reading = readings.get(visit.reading_id)
        bp = (
            f"{int(reading.systolic_bp)}/{int(reading.diastolic_bp)}"
            if reading is not None and reading.systolic_bp is not None and reading.diastolic_bp is not None
            else "-"
        )
        visit_rows.append(
            [
                _day(timezone.localtime(visit.visited_at).date()),
                _text(visit.contact_number),
                _text(visit.weight_kg),
                bp,
                _text(visit.fundal_height_cm),
                _text(visit.fetal_heart_rate_bpm),
                visit.urine_protein.replace("_", " "),
            ]
        )
    schedule_rows = [
        [str(row["number"]), f"{row['target_week']} weeks", _day(row["target_date"]), row["status"].replace("_", " ")]
        for row in visit_services.contact_rows(pregnancy, visits, today=timezone.localdate())
    ]
    actions = (
        ClinicalReminderAction.objects.filter(
            pregnancy=pregnancy, organization_id=organization_id, action=reminder_catalogue.ACTION_DONE
        )
        .exclude(
            # Review batch 58: that a depression screen was done is screening detail,
            # hidden from non-clinicians in her reminders (review batch 34), and any
            # staff member may print the card. Screening is never printed.
            code=reminder_catalogue.EPDS_SCREEN
        )
        .order_by("done_on", "created_at")
    )
    reminder_rows = [
        [
            reminder_catalogue.BY_CODE[a.code].label if a.code in reminder_catalogue.BY_CODE else a.code,
            _day(a.done_on),
            f"dose {a.dose_number}" if a.dose_number else "",
        ]
        for a in actions
    ]
    contact_rows = [[c.name, _text(c.relation), _text(c.phone)] for c in contacts_for(patient)]
    tables = [
        (
            ["Visit date", "Contact", "Weight (kg)", "BP (mmHg)", "Fundal height (cm)", "FHR (bpm)", "Urine protein"],
            visit_rows or [["No visits recorded", "", "", "", "", "", ""]],
        ),
        (["WHO contact", "Target", "Around", "Status"], schedule_rows or [["-", "-", "-", "EDD unknown"]]),
        (["Done (clinical reminders)", "On", "Detail"], reminder_rows or [["Nothing recorded yet", "", ""]]),
        (
            ["Latest lab value", "Value", "Measured", "Source"],
            _latest_labs(pregnancy, organization_id) or [["-", "-", "-", "-"]],
        ),
        (["Emergency contact", "Relation", "Phone"], contact_rows or [["None on file", "", ""]]),
    ]
    lines.append(_birth_plan_line(pregnancy, organization_id))
    lines.append(REVIEW_LINE)
    return lines, tables


def _birth_plan_line(pregnancy, organization_id) -> str:
    """Phase 19 (P3): her planned place of birth from the plan she wrote."""
    from momcare_platform.modules.pregnancy.companion.models import BirthPlan  # noqa: PLC0415

    plan = BirthPlan.objects.filter(pregnancy=pregnancy, organization_id=organization_id).first()
    if plan is None:
        return "Birth plan: not written yet (she writes it in the MomCare app)."
    place = plan.get_planned_place_display()
    if plan.planned_facility_name:
        place = f"{place}: {plan.planned_facility_name}"
    reviewed = (
        f"reviewed {_day(timezone.localtime(plan.reviewed_at).date())}" if plan.reviewed_at else "not yet reviewed"
    )
    return f"Birth plan: planned place of birth {place} ({reviewed})."


def discharge_summary(printout: PatientPrintout) -> tuple[list[str], list]:
    from momcare_platform.modules.pregnancy.care_plans.models import CarePlanMedication  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.delivery import catalogue as delivery_catalogue  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.delivery import services as delivery  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.delivery.models import BirthRecord, Newborn  # noqa: PLC0415

    pregnancy, patient = printout.pregnancy, printout.patient
    organization_id = printout.organization_id
    lines = _identity_lines(patient, pregnancy, printout.organization)
    lines.append(
        f"Episode: {pregnancy.get_status_display()}, outcome date {_day(pregnancy.outcome_date)}; discharged "
        f"{_when(pregnancy.discharged_at)} ({pregnancy.get_discharge_reason_display() or '-'})"
    )
    birth = BirthRecord.objects.filter(pregnancy=pregnancy, organization_id=organization_id).first()
    tables: list = []
    if birth is not None:
        age = gestational_age_at_birth(pregnancy.edd, birth.delivered_on)
        complications = [dict(delivery_catalogue.COMPLICATION_CHOICES).get(c, c) for c in birth.complications or []]
        if birth.complications_other:
            complications.append(birth.complications_other)
        lines += [
            f"Birth: {_when(birth.delivered_at)} at {birth.get_place_display().lower()}"
            + (f" ({birth.facility_name})" if birth.facility_name else ""),
            f"Mode: {birth.get_mode_display()}; gestational age at birth: {age if age else 'unknown'}",
            f"Estimated blood loss: {_text(birth.estimated_blood_loss_ml)} ml; attended by: "
            f"{birth.get_attended_by_display().lower()}",
            "Complications: " + (", ".join(complications) or "none recorded"),
        ]
        babies = Newborn.objects.filter(birth_record=birth).order_by("order")
        tables.append(
            (
                ["Baby", "Outcome", "Sex", "Birth weight (g)", "Apgar 1/5", "Breastfed in 1 h"],
                [
                    [
                        str(b.order),
                        b.get_outcome_display(),
                        _text(b.get_sex_display() if b.sex else ""),
                        _text(b.birth_weight_g),
                        f"{_text(b.apgar_1)}/{_text(b.apgar_5)}",
                        _text(b.breastfed_within_1h),
                    ]
                    for b in babies
                ],
            )
        )
    else:
        lines.append("Birth: no birth record on file.")
    rows = delivery.pnc_rows(pregnancy, birth, delivery.pnc_visits(pregnancy))
    tables.append(
        (
            ["Postnatal contact", "Window", "Status", "Family planning"],
            [
                [
                    str(row["number"]),
                    row["label"],
                    row["status"].replace("_", " "),
                    "; ".join(
                        (v.get_fp_method_chosen_display() if v.fp_method_chosen else "counselled")
                        for v in row["visits"]
                        if v.fp_counselling_done
                    )
                    or "-",
                ]
                for row in rows
            ]
            or [["-", "No birth recorded", "-", "-"]],
        )
    )
    medicines = CarePlanMedication.objects.filter(
        care_plan__pregnancy=pregnancy, is_active=True, care_plan__pregnancy__patient__organization_id=organization_id
    ).order_by("created_at")
    tables.append((["Medicines on her care plan"], [[m.text] for m in medicines] or [["None recorded"]]))
    lines.append(f"Follow-up: {pregnancy.discharge_note or 'none written'}")
    lines.append("Family planning is recorded as counselled and chosen by her; it is not a prescription.")
    lines.append(REVIEW_LINE)
    return lines, tables


BUILDERS = {
    PatientPrintout.KIND_ANTENATAL_CARD: antenatal_card,
    PatientPrintout.KIND_DISCHARGE_SUMMARY: discharge_summary,
}


def check_allowed(kind: str, pregnancy, *, for_her: bool) -> None:
    """A discharge summary needs a birth record or an ended episode; she can
    ask for hers once she is discharged (design C9)."""
    if kind != PatientPrintout.KIND_DISCHARGE_SUMMARY:
        return
    if for_her and pregnancy.is_active:
        raise PrintoutError("Your discharge summary is ready once your care episode has ended.", code="not_discharged")
    if pregnancy.is_active and pregnancy.birth is None:
        raise PrintoutError("No birth recorded and the episode is open: nothing to summarise yet.", code="nothing_yet")


def request_printout(*, pregnancy, kind: str, by) -> PatientPrintout:
    printout = PatientPrintout.objects.create(
        organization_id=pregnancy.patient.organization_id,
        patient_id=pregnancy.patient_id,
        pregnancy=pregnancy,
        kind=kind,
        requested_by=by,
    )
    from momcare_platform.modules.pregnancy.reports.tasks import build_printout_task  # noqa: PLC0415

    enqueue(build_printout_task, str(printout.pk), inline=lambda: run_printout(printout))
    return printout


def run_printout(printout: PatientPrintout) -> PatientPrintout:
    if printout.status != PatientPrintout.STATUS_QUEUED:
        return printout  # a redelivered job changes nothing
    if printout.patient.organization_id != printout.organization_id:
        # Transferred after the request: her record (MRN, contacts, visits) is
        # the receiving hospital's now and must not go into this one's PDF.
        printout.status = PatientPrintout.STATUS_FAILED
        printout.error = "She has moved to another hospital; this printout was not built."
        printout.finished_at = timezone.now()
        printout.save()
        return printout
    try:
        # A savepoint: inline, this runs inside the request's transaction, and a
        # database error must fail the printout, not the request.
        # Every time on the card in her hospital's zone (her branch's, else the
        # hospital's): the server's zone is UTC, so a reading at 09:00 in
        # Karachi printed as 04:00 and a birth after midnight on the day before.
        with transaction.atomic(), timezone.override(resolve_location_tz(printout.patient.location)):
            lines, tables = BUILDERS[printout.kind](printout)
            title = f"{TITLES[printout.kind]} -- {printout.patient.full_name}"
            printed = f"Printed {timezone.localtime():%Y-%m-%d %H:%M %Z}"
            data = render_pdf(title, [printed, *lines], tables)
            stamp = timezone.now().strftime("%Y%m%d-%H%M")
            printout.asset = store_generated(
                data,
                filename=f"momcare-{printout.kind.replace('_', '-')}-{stamp}.pdf",
                mime_type="application/pdf",
                extension="pdf",
                organization=printout.organization,
                created_by=printout.requested_by,
                category=MediaAsset.CATEGORY_CLINICAL_PRINTOUT,
                purpose=MediaAsset.PURPOSE_PRINTOUT,
                expires_at=timezone.now() + timedelta(hours=retention.effective("printouts")),
            )
            printout.status = PatientPrintout.STATUS_READY
    except Exception:
        logger.exception("Printout %s failed", printout.pk)
        printout.asset = None
        printout.status = PatientPrintout.STATUS_FAILED
        printout.error = "The printout could not be built. Please try again."
    printout.finished_at = timezone.now()
    printout.save()
    return printout
