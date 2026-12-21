"""Her data, machine-readable (Phase 13).

``request_export`` records the ask and hands it to ``enqueue()`` (queue
``default``; inline when there is no broker). ``run_export`` builds one JSON
file and never raises: a failure is a ``failed`` export with a reason. The
file is stored like a Phase 12 report export -- private media storage under a
random key, ``MediaAsset(category=data_export)`` with **no hospital and no
patient on it** (so no hospital document list or RLS context ever reaches it),
leaving only through the 5-minute signed link minted for her, and expiring
after ``MOMCARE_DATA_EXPORT_HOURS`` (``cleanup_media`` removes the bytes).

Every query below filters on her account (``user``) or on the patient records
that account owns, by id: the builder runs under ``bypass_rls()`` (a worker has
no tenant, and her pre-enrolment rows have no hospital), so the filters are the
security. What she can already see in the app is what goes in -- readings
without the device id, risk as the level and the plain sentence the app
shows, alerts in plain words (never the tier, who was told, staff notes or the
model's numbers), her care plans as the app shows them, documents as metadata
(each file is downloaded in the app, through its own signed link).
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta

from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from momcare_platform.core.common import retention
from momcare_platform.core.common.obstetrics import calculate_gestational_age
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.common.tasks import enqueue
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.services import store_generated
from momcare_platform.core.patients import consents as consent_service
from momcare_platform.core.patients import profile as patient_profile
from momcare_platform.core.patients.models import (
    EmergencyContact,
    Patient,
    PatientConsentEvent,
    PatientJoinRequest,
    Pregnancy,
)
from momcare_platform.modules.pregnancy.alerts.api.serializers import MyAlertSerializer
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.care_plans.api.serializers import plan_payload
from momcare_platform.modules.pregnancy.care_plans.models import CarePlan
from momcare_platform.modules.pregnancy.companion import services as companion_services
from momcare_platform.modules.pregnancy.companion.models import BirthPlan, ContractionSession, FetalMovementLog
from momcare_platform.modules.pregnancy.delivery import services as delivery_services
from momcare_platform.modules.pregnancy.delivery.api.serializers import my_birth_payload
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord, Newborn
from momcare_platform.modules.pregnancy.family.models import FamilyAccessGrant
from momcare_platform.modules.pregnancy.labs.models import LabResult
from momcare_platform.modules.pregnancy.mental_health.models import MentalHealthScreening
from momcare_platform.modules.pregnancy.nutrition.models import NUTRIENT_FIELDS, HydrationEntry, MealEntry
from momcare_platform.modules.pregnancy.privacy.models import PatientDataExport
from momcare_platform.modules.pregnancy.shared import local_today
from momcare_platform.modules.pregnancy.visits import schedule as anc_schedule_rules
from momcare_platform.modules.pregnancy.visits import services as visit_services
from momcare_platform.modules.pregnancy.visits.api.serializers import my_visit_payload
from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit
from momcare_platform.modules.pregnancy.vitals.api.serializers import plain_reason
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment, VitalReading

logger = logging.getLogger(__name__)

FORMAT = "momcare-patient-data-export"
AUDIT_RESOURCE = "data-export"
VERSION = 1

ACCOUNT_FIELDS = [
    "email",
    "first_name",
    "last_name",
    "phone",
    "date_of_birth",
    "language",
    "address_line1",
    "address_line2",
    "city",
    "state",
    "postal_code",
    "country",
    "country_code",
    "created_at",
]
PATIENT_FIELDS = [
    "id",
    "first_name",
    "last_name",
    "date_of_birth",
    "phone",
    "national_id",
    "blood_group",
    "food_allergies",
    "dietary_preference",
    "mrn",
    "consent_date",
    "address_line1",
    "address_line2",
    "city",
    "state",
    "postal_code",
    "country",
    "created_at",
]
PREGNANCY_FIELDS = [
    "id",
    "lmp",
    "edd",
    "edd_source",
    "gravida",
    "para",
    "status",
    "outcome_date",
    # Phase 16: the obstetric history her hospital recorded (C6) and the
    # weight-gain baseline (C2).
    *Pregnancy.FACTOR_FIELDS,
    "previous_birth_date",
    "height_cm",
    "pre_pregnancy_weight_kg",
    "pre_pregnancy_weight_source",
    "created_at",
]
READING_FIELDS = [
    "id",
    "pregnancy_id",
    "recorded_at",
    "source",
    "systolic_bp",
    "diastolic_bp",
    "heart_rate",
    "body_temp_f",
    "hemoglobin",
    "blood_glucose",
    "glucose_context",
    "spo2",
    "respiratory_rate",
    "stress_score",
    "phys_activity_score",
    "steps",
    "sleep_minutes",
    "window_start",
    "window_end",
    "window_quality",
]
LAB_FIELDS = [
    "id",
    "pregnancy_id",
    "analyte",
    "value",
    "unit",
    "reference_low",
    "reference_high",
    "reference_text",
    "collected_on",
    "glucose_context",
    "verified_at",
]
NOTES = [
    "This file holds the data MomCare keeps about you, as you can see it in the app.",
    "Temperatures are in degrees Fahrenheit. Blood glucose is mg/dL, haemoglobin g/dL.",
    "risk_changes lists each time your risk level changed; risk_counts counts every assessment.",
    "Documents are listed, not included: open each one in the app to download it.",
    "Your hospital keeps your medical record even if you close your account.",
]


# ── Building the document ────────────────────────────────────────────────────


def _rows(queryset, fields):
    return list(queryset.values(*fields))


def _her_patients(user):
    return Patient.objects.filter(user=user).select_related("organization", "location")


def build_sections(user) -> list[tuple[str, object]]:
    """(name, value) in file order. Readings are an iterator (the largest
    section by far: one row per five-minute band window)."""
    patients = list(_her_patients(user))
    patient_ids = [p.pk for p in patients]
    pregnancies = list(
        Pregnancy.objects.filter(patient_id__in=patient_ids)
        .select_related("birth_record", "patient__location")
        .order_by("created_at")
    )
    pregnancy_ids = [p.pk for p in pregnancies]
    # Each pregnancy's own day is her branch's (review batch 47): the server's
    # UTC date put her export a day off her app after local midnight.
    today_of = {p.pk: local_today(p) for p in pregnancies}

    account = {field: getattr(user, field) for field in ACCOUNT_FIELDS}
    account["role"] = user.role_code
    hospital_records = []
    for patient in patients:
        row = {field: getattr(patient, field) for field in PATIENT_FIELDS}
        row["hospital"] = patient.organization.name
        row["location"] = patient.location.name
        hospital_records.append(row)
    pregnancy_rows = []
    for pregnancy in pregnancies:
        row = {field: getattr(pregnancy, field) for field in PREGNANCY_FIELDS}
        # Frozen at the birth (Phase 18): the episode stays active postnatally,
        # and the count went on ("44w") weeks after she gave birth (batch 47).
        ga = (
            calculate_gestational_age(pregnancy.edd, pregnancy.delivered_on or today_of[pregnancy.pk])
            if pregnancy.status == Pregnancy.STATUS_ACTIVE
            else None
        )
        row["gestational_age_today"] = str(ga) if ga is not None else None
        row["patient_id"] = pregnancy.patient_id
        pregnancy_rows.append(row)

    consent_subjects = [user, *patients]
    consents = []
    for subject in consent_subjects:
        for purpose, current in consent_service.current_state(subject).items():
            if current is not None:
                consents.append(
                    {
                        "purpose": purpose,
                        "status": current.status,
                        "text_version": current.text_version,
                        "changed_at": current.changed_at,
                        "recorded_via": current.recorded_via,
                    }
                )
    consent_ids = [c.pk for s in consent_subjects for c in consent_service.consents_for(s)]
    consent_events = _rows(
        PatientConsentEvent.objects.filter(consent_id__in=consent_ids).order_by("created_at"),
        ["purpose", "status", "previous_status", "text_version", "recorded_via", "note", "created_at"],
    )

    assessments = RiskAssessment.objects.filter(pregnancy_id__in=pregnancy_ids)
    risk_changes = [
        {
            "assessed_at": a.assessed_at,
            "pregnancy_id": a.pregnancy_id,
            "reading_id": a.reading_id,
            "risk_level": a.final_risk_level,
            "reason": plain_reason(a),
        }
        for a in assessments.filter(level_changed=True).order_by("assessed_at").iterator()
    ]
    risk_counts: dict[str, int] = {}
    for level in assessments.values_list("final_risk_level", flat=True).iterator():
        risk_counts[level] = risk_counts.get(level, 0) + 1

    alerts = MyAlertSerializer(
        Alert.objects.filter(pregnancy_id__in=pregnancy_ids).select_related("assessment").order_by("raised_at"),
        many=True,
    ).data
    plans = [
        plan_payload(plan, for_patient=True)
        for plan in CarePlan.objects.filter(pregnancy_id__in=pregnancy_ids)
        .select_related("pregnancy__patient__organization", "reviewed_by", "finalized_by")
        .order_by("period_start")
    ]
    documents = _rows(
        MediaAsset.objects.filter(is_deleted=False)
        .filter(_documents_filter(user, patient_ids))
        .exclude(
            category__in=(
                MediaAsset.CATEGORY_DATA_EXPORT,
                MediaAsset.CATEGORY_REPORT_EXPORT,
                MediaAsset.CATEGORY_CLINICAL_PRINTOUT,
            )
        )
        .order_by("created_at"),
        ["id", "category", "original_filename", "mime_type", "size_bytes", "description", "created_at"],
    )
    labs = _rows(LabResult.objects.filter(patient_id__in=patient_ids).order_by("collected_on"), LAB_FIELDS)
    contacts = _rows(
        EmergencyContact.objects.filter(is_active=True)
        .filter(_owner_filter(user, patient_ids))
        .order_by("-is_primary", "created_at"),
        ["name", "relation", "phone", "email", "is_primary"],
    )
    join_requests = [
        {
            "hospital": r.organization.name,
            "status": r.status,
            "created_at": r.created_at,
            "decided_at": r.decided_at,
            "decision_note": r.decision_note,
        }
        for r in PatientJoinRequest.objects.filter(user=user).select_related("organization").order_by("created_at")
    ]
    # Phase 14: her food log as she sees it in the app (removed entries excluded).
    food_log = _rows(
        MealEntry.objects.filter(patient_id__in=patient_ids, is_deleted=False).order_by("log_date", "created_at"),
        [
            "log_date",
            "meal_slot",
            "source",
            "provider",
            "food_name",
            "serving_description",
            "servings",
            "note",
            *NUTRIENT_FIELDS,
            "created_at",
        ],
    )
    # 11 Dec 2026: her water log as she sees it (removed drinks excluded).
    water_log = _rows(
        HydrationEntry.objects.filter(patient_id__in=patient_ids, is_deleted=False).order_by("log_date", "created_at"),
        ["log_date", "amount_ml", "drink", "created_at"],
    )
    # Phase 16: her antenatal visits as her app shows them (no clinician notes).
    visit_rows = list(
        ClinicalVisit.objects.filter(pregnancy_id__in=pregnancy_ids)
        .prefetch_related("location")
        .order_by("visited_at")
    )
    visit_readings = {
        r.pk: r for r in VitalReading.objects.filter(pk__in=[v.reading_id for v in visit_rows if v.reading_id])
    }
    visits = [
        my_visit_payload(v, reading=visit_readings.get(v.reading_id) if v.reading_id else None)
        for v in visit_rows
        if v.kind == ClinicalVisit.KIND_ANC
    ]
    # Phase 18: her postnatal visits, birth records (as her app shows them) and
    # her own screening answers with their dates -- never a score or a label.
    postnatal_visits = [
        my_visit_payload(v, reading=visit_readings.get(v.reading_id) if v.reading_id else None)
        for v in visit_rows
        if v.kind == ClinicalVisit.KIND_PNC
    ]
    births = []
    for record in BirthRecord.objects.filter(pregnancy_id__in=pregnancy_ids).select_related("pregnancy"):
        pregnancy = record.pregnancy
        rows = delivery_services.pnc_rows(pregnancy, record, delivery_services.pnc_visits(pregnancy))
        births.append(
            {
                "pregnancy_id": record.pregnancy_id,
                **my_birth_payload(record, pregnancy, list(Newborn.objects.filter(birth_record=record)), rows),
            }
        )
    screenings = [
        {
            "pregnancy_id": row.pregnancy_id,
            "instrument": row.definition.short_name,
            "completed_at": row.completed_at,
            "answers": [
                {"number": item.number, "question": item.text, "answer": item.options[index].text}
                for item, index in zip(row.definition.items, row.answers, strict=False)
            ],
        }
        for row in MentalHealthScreening.objects.filter(pregnancy_id__in=pregnancy_ids).order_by("completed_at")
    ]
    # Phase 17: her WHO check-up plan per pregnancy, as her app shows it.
    anc_schedule = [
        {
            "pregnancy_id": pregnancy.pk,
            "contacts": [
                anc_schedule_rules.her_contact(row)
                for row in visit_services.contact_rows(
                    pregnancy,
                    [v for v in visit_rows if v.pregnancy_id == pregnancy.pk and v.kind == ClinicalVisit.KIND_ANC],
                    today=today_of[pregnancy.pk],
                )
            ],
        }
        for pregnancy in pregnancies
    ]
    # Phase 19: her movement log, contraction sessions, birth plan(s) and the
    # family access she gave, as her app shows them.
    fetal_movements = [
        {
            "pregnancy_id": log.pregnancy_id,
            "started_at": log.started_at,
            "duration_minutes": log.duration_minutes,
            "movements_counted": log.movements_counted,
            "pattern": log.pattern,
            "note": log.note,
            "reported_as_danger_sign": log.symptom_report_id is not None,
        }
        for log in FetalMovementLog.objects.filter(pregnancy_id__in=pregnancy_ids).order_by("started_at")
    ]
    contraction_sessions = [
        {
            "pregnancy_id": session.pregnancy_id,
            "started_at": session.started_at,
            "ended_at": session.ended_at,
            "contractions": session.contractions,
            "numbers": companion_services.contraction_numbers(session),
            "note": session.note,
        }
        for session in ContractionSession.objects.filter(pregnancy_id__in=pregnancy_ids).order_by("started_at")
    ]
    birth_plans = [
        {
            "pregnancy_id": plan.pregnancy_id,
            **companion_services.plan_core(plan),
            "edited_at": plan.edited_at,
            "reviewed_at": plan.reviewed_at,
            "review_note": plan.review_note,
        }
        for plan in BirthPlan.objects.filter(Q(pregnancy_id__in=pregnancy_ids) | Q(user=user)).order_by("created_at")
    ]
    family_access = [
        {
            "name": grant.name,
            "relation": grant.relation,
            "email": grant.invite_email,
            "scopes": grant.scopes,
            "status": grant.effective_status,
            "invited_at": grant.invited_at,
            "accepted_at": grant.accepted_at,
            "revoked_at": grant.revoked_at,
        }
        for grant in FamilyAccessGrant.objects.filter(patient_user=user).order_by("created_at")
    ]
    # Phase 21: the NGO records she linked to her app, as her app shows them.
    from momcare_platform.modules.pregnancy.community.api.her_views import her_community_export  # noqa: PLC0415

    community_records = her_community_export(user)
    # Care messaging (21 Dec 2026): every message between her and a care team,
    # at any hospital that had her (kept with the sender on a transfer), as her
    # app shows them -- never the urgency flag, a handling note or who handled it.
    from momcare_platform.modules.pregnancy.messaging.models import CareMessage  # noqa: PLC0415

    care_messages = [
        {
            "sent_at": m.created_at,
            "hospital": m.organization.name,
            "from": "you" if m.direction == CareMessage.FROM_PATIENT else "care_team",
            "author": (m.author.get_full_name() or "") if m.direction == CareMessage.FROM_TEAM else None,
            "text": m.text,
            "pregnancy_id": m.pregnancy_id,
            "read_at": m.read_by_patient_at,
            "answered": m.handled_at is not None if m.direction == CareMessage.FROM_PATIENT else None,
        }
        for m in CareMessage.objects.filter(patient_id__in=patient_ids)
        .select_related("organization", "author")
        .order_by("created_at")
    ]
    readings = (
        VitalReading.objects.filter(pregnancy_id__in=pregnancy_ids).order_by("recorded_at").values(*READING_FIELDS)
    )

    return [
        ("format", FORMAT),
        ("version", VERSION),
        ("generated_at", timezone.now()),
        ("notes", NOTES),
        ("account", account),
        ("profile", patient_profile.profile_values(user)),
        ("hospital_records", hospital_records),
        ("pregnancies", pregnancy_rows),
        ("consents", consents),
        ("consent_history", consent_events),
        ("emergency_contacts", contacts),
        ("join_requests", join_requests),
        ("risk_counts", risk_counts),
        ("risk_changes", risk_changes),
        ("alerts", alerts),
        ("care_plans", plans),
        ("lab_results", labs),
        ("documents", documents),
        ("food_log", food_log),
        ("water_log", water_log),
        ("antenatal_visits", visits),
        ("anc_schedule", anc_schedule),
        ("births", births),
        ("postnatal_visits", postnatal_visits),
        ("mental_health_screenings", screenings),
        ("fetal_movements", fetal_movements),
        ("contraction_sessions", contraction_sessions),
        ("birth_plans", birth_plans),
        ("family_access", family_access),
        ("community_records", community_records),
        ("care_messages", care_messages),
        ("readings", readings.iterator(chunk_size=2000)),
    ]


def _documents_filter(user, patient_ids):
    # Her record's documents, and her own uploads before any hospital had her.
    return Q(patient_id__in=patient_ids) | Q(uploaded_by=user, patient__isnull=True, organization__isnull=True)


def _owner_filter(user, patient_ids):
    return Q(patient_id__in=patient_ids) | Q(user=user, patient__isnull=True)


def render(sections) -> tuple[bytes, dict[str, int]]:
    """One JSON object, written section by section; readings streamed row by
    row so a year of band windows never sits in memory as Python objects."""
    encoder = DjangoJSONEncoder(ensure_ascii=False)
    parts: list[str] = ["{"]
    counts: dict[str, int] = {}
    for index, (name, value) in enumerate(sections):
        parts.append(("," if index else "") + json.dumps(name) + ":")
        if hasattr(value, "__next__"):  # an iterator: a streamed list
            parts.append("[")
            n = 0
            for row in value:
                parts.append(("," if n else "") + encoder.encode(row))
                n += 1
            parts.append("]")
            counts[name] = n
        else:
            parts.append(encoder.encode(value))
            if isinstance(value, list):
                counts[name] = len(value)
    parts.append("}")
    return "".join(parts).encode("utf-8"), counts


# ── Lifecycle ────────────────────────────────────────────────────────────────


# A queued or running export older than this was lost (a worker redeploy, the
# task's 10-minute hard limit): without an end, every later request answered
# 409 ``export_in_progress`` for good. Queue wait plus the hard limit, with room.
STALE_EXPORT_MINUTES = 30


def live_export_for(user) -> PatientDataExport | None:
    stale_before = timezone.now() - timedelta(minutes=STALE_EXPORT_MINUTES)
    PatientDataExport.objects.filter(
        user=user, status__in=PatientDataExport.LIVE_STATUSES, created_at__lt=stale_before
    ).update(
        status=PatientDataExport.STATUS_FAILED,
        error="Gathering your data took too long. Please ask again.",
        finished_at=timezone.now(),
        updated_at=timezone.now(),
    )
    return PatientDataExport.objects.filter(user=user, status__in=PatientDataExport.LIVE_STATUSES).first()


def request_export(user) -> PatientDataExport:
    export = PatientDataExport.objects.create(user=user, organization_id=user.organization_id)
    from momcare_platform.modules.pregnancy.privacy.tasks import build_data_export_task  # noqa: PLC0415

    enqueue(build_data_export_task, str(export.pk), inline=lambda: run_export(export))
    return export


def run_export(export: PatientDataExport) -> PatientDataExport:
    if export.is_finished:
        return export  # a redelivered job changes nothing
    with bypass_rls():
        if not type(export.user).objects.filter(pk=export.user_id, is_active=True).exists():
            # Review batch 56: an export still queued when her account was closed
            # (or suspended) is never built: it would store a fresh copy of her data.
            export.status = PatientDataExport.STATUS_FAILED
            export.error = "This account is closed."
            export.finished_at = timezone.now()
            export.save(update_fields=["status", "error", "finished_at", "updated_at"])
            return export
        export.status = PatientDataExport.STATUS_RUNNING
        export.started_at = timezone.now()
        export.save(update_fields=["status", "started_at", "updated_at"])
        try:
            # A savepoint: inline, this runs inside her request's transaction,
            # and a database error must fail the export, not the request.
            with transaction.atomic():
                user = export.user
                data, counts = render(build_sections(user))
                stamp = timezone.now().strftime("%Y%m%d-%H%M")
                export.asset = store_generated(
                    data,
                    filename=f"momcare-my-data-{stamp}.json",
                    mime_type="application/json",
                    extension="json",
                    organization=None,
                    created_by=user,
                    category=MediaAsset.CATEGORY_DATA_EXPORT,
                    purpose=MediaAsset.PURPOSE_DATA_EXPORT,
                    expires_at=timezone.now() + timedelta(hours=retention.effective("data_exports")),
                )
                export.section_counts = counts
                export.status = PatientDataExport.STATUS_READY
        except Exception:
            logger.exception("Data export %s failed", export.pk)
            export.asset = None
            export.status = PatientDataExport.STATUS_FAILED
            export.error = "Your data could not be gathered. Please try again later."
        export.finished_at = timezone.now()
        export.save()
    return export
