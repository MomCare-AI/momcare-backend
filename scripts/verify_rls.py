"""Prove the row-level security policies work, against a role that cannot
bypass them.

Not a pytest test, on purpose. Proving RLS needs a real, ordinary Postgres
role -- ``CREATE ROLE`` and the data it must see have to actually commit, so a
second physical connection can see them, and that requires disabling the
rollback-based isolation pytest normally gives each test. Trying that inside
the shared test suite corrupted the migration-seeded Role rows for every other
test that ran after it, in whatever process ran next -- discovered the hard
way while building this. That risk is not worth taking against a database
other tests depend on, so this runs on demand instead, against a disposable
scratch database, and cleans up after itself even on failure.

Run it after touching the policies in
``organization/migrations/0006_row_level_security.py``:

    uv run python scripts/verify_rls.py

Exit code is 0 only if every check below passed.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import django
import psycopg

# Running this as `python scripts/verify_rls.py` puts scripts/ on sys.path,
# not the project root, so `config` is not importable — the documented command
# failed with ModuleNotFoundError until this line existed.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.local")
django.setup()

from django.conf import settings  # noqa: E402
from django.db import connections  # noqa: E402

SCRATCH_DB = f"rls_verify_{uuid.uuid4().hex[:8]}"
ROLE = "rls_verify_probe"
PASSWORD = "verify-only-not-a-real-credential"

failures: list[str] = []


def check(label: str, condition: bool) -> None:
    mark = "OK  " if condition else "FAIL"
    print(f"  [{mark}] {label}")
    if not condition:
        failures.append(label)


def admin_conn():
    db = settings.DATABASES["default"]
    return psycopg.connect(
        host=db["HOST"] or "localhost",
        port=db["PORT"] or 5432,
        dbname="postgres",
        user=db["USER"],
        password=db["PASSWORD"],
        autocommit=True,
    )


def probe_conn(dbname: str):
    db = settings.DATABASES["default"]
    conn = psycopg.connect(
        host=db["HOST"] or "localhost",
        port=db["PORT"] or 5432,
        dbname=dbname,
        user=ROLE,
        password=PASSWORD,
    )
    conn.autocommit = True
    return conn


# --fresh (or VERIFY_RLS_FRESH=1): build the scratch database empty and run the
# migrations into it, instead of cloning the source with TEMPLATE. A TEMPLATE
# clone needs the source to have no other connections, which a live database
# never has, and it would copy every real row (patient data) into the scratch
# database; the migrations alone carry every policy this script checks. In this
# mode the live database is only read: its policies and RLS flags are compared
# against the freshly migrated ones, so drift on production is caught too.
FRESH = "--fresh" in sys.argv[1:] or os.environ.get("VERIFY_RLS_FRESH") == "1"

_POLICY_SNAPSHOT = """
    SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
           COALESCE(json_agg(json_build_array(p.polname, p.polcmd, p.polpermissive,
                    pg_get_expr(p.polqual, p.polrelid), pg_get_expr(p.polwithcheck, p.polrelid))
                    ORDER BY p.polname) FILTER (WHERE p.polname IS NOT NULL), '[]')::text
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
    LEFT JOIN pg_policy p ON p.polrelid = c.oid
    WHERE c.relkind IN ('r', 'p')
    GROUP BY c.relname, c.relrowsecurity, c.relforcerowsecurity
"""


def _policy_snapshot(conn) -> dict[str, tuple]:
    with conn.cursor() as cur:
        cur.execute(_POLICY_SNAPSHOT)
        return {row[0]: row[1:] for row in cur.fetchall()}


def compare_live_policies(src_db: str) -> None:
    """Read-only: the live database's RLS flags and policies must equal the migrations'."""
    db = settings.DATABASES["default"]
    kwargs = {
        "host": db["HOST"] or "localhost",
        "port": db["PORT"] or 5432,
        "user": db["USER"],
        "password": db["PASSWORD"],
    }
    with psycopg.connect(dbname=src_db, **kwargs) as live, psycopg.connect(dbname=SCRATCH_DB, **kwargs) as fresh:
        live_rows, fresh_rows = _policy_snapshot(live), _policy_snapshot(fresh)
    print(f"\nComparing the live database's RLS against the migrations ({len(fresh_rows)} tables):")
    rls_tables = [t for t, (enabled, _forced, _p) in fresh_rows.items() if enabled]
    missing = sorted(t for t in fresh_rows if t not in live_rows)
    check(
        "every migrated table exists in the live database" + (f" (missing: {missing})" if missing else ""), not missing
    )
    drift = sorted(t for t in rls_tables if t in live_rows and live_rows[t] != fresh_rows[t])
    check(
        f"all {len(rls_tables)} RLS tables have the same flags and policies live as in the migrations"
        + (f" (differ: {drift})" if drift else ""),
        not drift,
    )


def main() -> int:
    src_db = settings.DATABASES["default"]["NAME"]
    print(f"{'Migrating an empty' if FRESH else 'Cloning the current schema into a'} scratch database: {SCRATCH_DB}")

    with admin_conn() as admin:
        with admin.cursor() as cur:
            # A role left behind by an interrupted previous run would make the
            # DROP ROLE below fail with "objects still depend on it" - so any
            # stale scratch database sharing this script's naming pattern goes
            # first, then the role, in the only order Postgres accepts.
            cur.execute(
                "SELECT datname FROM pg_database WHERE datname LIKE 'rls_verify_%'",
            )
            for (stale_db,) in cur.fetchall():
                cur.execute(f'DROP DATABASE IF EXISTS "{stale_db}" WITH (FORCE)')
            cur.execute(f'DROP ROLE IF EXISTS "{ROLE}"')

            if FRESH:
                cur.execute(f'CREATE DATABASE "{SCRATCH_DB}"')
            else:
                cur.execute(f'CREATE DATABASE "{SCRATCH_DB}" TEMPLATE "{src_db}"')
            cur.execute(f"CREATE ROLE \"{ROLE}\" LOGIN PASSWORD '{PASSWORD}' NOBYPASSRLS")

        try:
            if FRESH:
                from django.core.management import call_command  # noqa: PLC0415

                connections["default"].settings_dict["NAME"] = SCRATCH_DB
                connections["default"].close()
                call_command("migrate", interactive=False, verbosity=0)
                connections["default"].close()
                connections["default"].settings_dict["NAME"] = src_db
                # Compared before the cache table below exists: that table is not
                # made by a migration, so the live database may or may not have it.
                compare_live_policies(src_db)
                # Production can keep its cache in a database table (made by
                # createcachetable, not a migration); saving an Organization clears
                # its status cache, so the empty copy needs that table too.
                connections["default"].settings_dict["NAME"] = SCRATCH_DB
                connections["default"].close()
                call_command("createcachetable", verbosity=0)
                connections["default"].close()
                connections["default"].settings_dict["NAME"] = src_db
            with psycopg.connect(
                host=admin.info.host,
                port=admin.info.port,
                dbname=SCRATCH_DB,
                user=admin.info.user,
                password=settings.DATABASES["default"]["PASSWORD"],
                autocommit=True,
            ) as scratch_admin:
                with scratch_admin.cursor() as cur:
                    cur.execute(f'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{ROLE}"')
                    cur.execute(f'GRANT INSERT ON organization_auditlog TO "{ROLE}"')
                    # Phase 16: UPDATE granted so the append-only check below meets
                    # the trigger itself, not a missing privilege.
                    cur.execute(f'GRANT UPDATE ON users_authevent TO "{ROLE}"')
                    # Phase 17: the same for the reminder history's own trigger.
                    cur.execute(f'GRANT UPDATE, DELETE ON reminders_clinicalreminderaction TO "{ROLE}"')
                    # Phase 18: and for the screening tables' append-only trigger.
                    cur.execute(
                        "GRANT UPDATE, DELETE ON mental_health_mentalhealthscreening, "
                        f'mental_health_screeningfollowup TO "{ROLE}"'
                    )
                    # Phase 20: the support messages' and content versions' own
                    # triggers (append-only / immutable once submitted).
                    cur.execute(f'GRANT UPDATE, DELETE ON support_supportmessage, content_contentversion TO "{ROLE}"')
                    # Phase 21: the community tables' own triggers (immutable once
                    # synced / append-only).
                    cur.execute(
                        "GRANT UPDATE, DELETE ON community_homevisit, community_screeningresult, "
                        "community_communityconsentevent, community_communityreferralevent, "
                        f'community_communityreferrallink, outreach_surveyresponse TO "{ROLE}"'
                    )
                    # Phase 22: the stock ledger's and the ambulance fixes' triggers.
                    cur.execute(
                        f'GRANT UPDATE, DELETE ON supplies_stockmovement, emergencies_ambulanceposition TO "{ROLE}"'
                    )

                # Two tenants, one patient each - the minimum needed to tell
                # isolation from coincidence. Built through Django's own ORM,
                # pointed at the scratch database, so every required column
                # gets its real default rather than being hand-guessed here.
                connections["default"].settings_dict["NAME"] = SCRATCH_DB
                connections["default"].close()

                from momcare_platform.core.ai.models import AISummaryTemplate  # noqa: PLC0415
                from momcare_platform.core.locations.models import Location  # noqa: PLC0415
                from momcare_platform.core.organization.models import Organization  # noqa: PLC0415
                from momcare_platform.core.patients.models import Patient  # noqa: PLC0415

                def make(name: str):
                    org = Organization.objects.create(name=name, country="Pakistan")
                    location = Location.objects.create(organization=org, name="Main")
                    # Patient carries BOTH location and a denormalised
                    # organization: the scoping path is still
                    # location__organization, but the direct column is NOT NULL
                    # (it scopes the per-hospital CNIC constraint). Omitting it
                    # here failed with an IntegrityError rather than a policy
                    # result, which is a stale probe, not a working one.
                    Patient.objects.create(
                        location=location,
                        organization=org,
                        first_name="Test",
                        last_name=name,
                        # The same MRN in both hospitals: since Phase 1 MRNs
                        # are unique per hospital, so this must not raise.
                        mrn="VERIFY-MRN-1",
                    )
                    return org.id

                ours = make("Verify Hospital A")
                theirs = make("Verify Hospital B")

                from momcare_platform.core.users.models import User as _User  # noqa: PLC0415

                our_user_id = _User.objects.create_user(
                    email=f"verify-{uuid.uuid4().hex[:6]}@example.test", password=None, organization_id=ours
                ).id

                # AISummaryTemplate's platform tier (organization=None) has
                # to be visible to EVERY hospital session, not just to
                # bypass_rls() callers -- _resolve_active_template() reads it
                # from an ordinary org-scoped session on every request-driven
                # trigger. A policy that only matches organization_id = <uuid>
                # would make the platform tier invisible there (NULL never
                # equals a uuid via =), which is exactly the bug this probe
                # exists to catch before it reaches production.
                _template_content = "Start with the patient's name, then the latest readings."
                AISummaryTemplate.objects.create(
                    organization_id=ours,
                    name="Verify Org Template",
                    content=_template_content,
                )
                AISummaryTemplate.objects.create(
                    organization=None,
                    name="Verify Platform Template",
                    content=_template_content,
                )

                # One of every care plan table per hospital, so the probe can
                # tell "sees only its own" from "sees nothing" (see check below).
                import datetime  # noqa: PLC0415

                from momcare_platform.core.patients.models import Pregnancy  # noqa: PLC0415
                from momcare_platform.core.users.models import Role, User  # noqa: PLC0415
                from momcare_platform.modules.pregnancy.care_plans import models as cp  # noqa: PLC0415

                def make_care_plan_rows(org_id, tag: str) -> None:
                    patient = Patient.objects.get(organization_id=org_id)
                    user = User.objects.create_user(
                        email=f"{tag}@rls-verify.test",
                        password=PASSWORD,
                        role=Role.objects.get(code="nurse"),
                    )
                    today = datetime.date.today()
                    pregnancy = Pregnancy.objects.create(patient=patient, edd=today + datetime.timedelta(days=140))
                    plan = cp.CarePlan.objects.create(
                        pregnancy=pregnancy,
                        month_number=1,
                        period_start=today,
                        period_end=today + datetime.timedelta(days=29),
                    )
                    cp.CarePlanSectionVersion.objects.create(
                        care_plan=plan, section="nutrition", content={}, state_key="k"
                    )
                    cp.CarePlanAdjustment.objects.create(
                        care_plan=plan,
                        section="nutrition",
                        item_key="oats",
                        action="remove",
                        list_name="meals",
                        added_by=user,
                    )
                    cp.CarePlanMedication.objects.create(care_plan=plan, text="x", added_by=user)
                    cp.CarePlanNote.objects.create(care_plan=plan, text="x", added_by=user)
                    week = cp.CareWeek.objects.create(
                        care_plan=plan, week_number=0, week_start=today, week_end=today + datetime.timedelta(days=6)
                    )
                    cp.ReadingAdvice.objects.create(
                        care_plan=plan, week=week, risk_level="high", state_key="k", content={"tips": ["x"]}
                    )
                    cp.PlanCorrection.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        care_plan=plan,
                        section="nutrition",
                        item_key="oats",
                        action="remove",
                        edited_by=user,
                    )
                    cp.HospitalPreference.objects.create(organization_id=org_id, section="nutrition", item_key="oats")

                make_care_plan_rows(ours, "a")
                make_care_plan_rows(theirs, "b")

                # Phase 3: one data bound and one history row per hospital.
                from momcare_platform.modules.pregnancy.vitals.models import (  # noqa: PLC0415
                    DataBound,
                    DataBoundChange,
                )

                for org_id in (ours, theirs):
                    DataBound.objects.create(
                        organization_id=org_id, metric="systolic_bp", normal_min=95, normal_max=150
                    )
                    DataBoundChange.objects.create(
                        organization_id=org_id,
                        level="organization",
                        metric="systolic_bp",
                        new_min=95,
                        new_max=150,
                        reason="verify",
                    )

                # Phase 4 (D22): one consent + one history row per hospital, and
                # one pre-enrolment consent (her account only, no hospital) that
                # no hospital session may see.
                from momcare_platform.core.patients.models import (  # noqa: PLC0415
                    PatientConsent,
                    PatientConsentEvent,
                )

                for org_id in (ours, theirs):
                    consent = PatientConsent.objects.create(
                        organization_id=org_id,
                        patient=Patient.objects.get(organization_id=org_id),
                        purpose="family_alerts",
                        status="granted",
                        text_version="2026-12-01",
                        recorded_via="staff",
                    )
                    PatientConsentEvent.objects.create(
                        consent=consent,
                        organization_id=org_id,
                        purpose="family_alerts",
                        status="granted",
                        text_version="2026-12-01",
                        recorded_via="staff",
                    )
                unenrolled = User.objects.create_user(email="unenrolled@rls-verify.test", password=PASSWORD)
                pre_enrolment = PatientConsent.objects.create(
                    user=unenrolled,
                    purpose="ngo_band_programme",
                    status="granted",
                    text_version="2026-12-01",
                    recorded_via="patient_app",
                )
                PatientConsentEvent.objects.create(
                    consent=pre_enrolment,
                    purpose="ngo_band_programme",
                    status="granted",
                    text_version="2026-12-01",
                    recorded_via="patient_app",
                )
                # Phase 5: one band and one band event per hospital, plus a
                # catalogue entry (platform reference data, no policy).
                from momcare_platform.modules.pregnancy.vitals.models import (  # noqa: PLC0415
                    Device,
                    DeviceEvent,
                    DeviceModel,
                )

                band_model = DeviceModel.objects.create(manufacturer="Verify", model_name=f"Band {SCRATCH_DB}")
                for org_id in (ours, theirs):
                    band = Device.objects.create(
                        organization_id=org_id, serial_number=f"VERIFY-{str(org_id)[:8]}", model=band_model
                    )
                    DeviceEvent.objects.create(organization_id=org_id, device=band, event_type="status_changed")
                    # Phase 15: one cuff calibration check per hospital.
                    from momcare_platform.modules.pregnancy.vitals.models import (  # noqa: PLC0415
                        DeviceCalibrationCheck,
                    )

                    calibrated = Patient.objects.get(organization_id=org_id)
                    DeviceCalibrationCheck.objects.create(
                        organization_id=org_id,
                        device=band,
                        patient=calibrated,
                        pregnancy=Pregnancy.objects.filter(patient=calibrated).first(),
                        measured_at=datetime.datetime.now(datetime.UTC),
                        reference_device="Verify cuff",
                        reference_systolic=120,
                        reference_diastolic=80,
                    )

                # Phase 6: one document, OCR job, lab review and lab result per
                # hospital, plus her own pre-hospital ID upload (no hospital)
                # that no hospital session may see.
                from momcare_platform.core.media.models import DocumentExtraction, MediaAsset  # noqa: PLC0415
                from momcare_platform.modules.pregnancy.labs.models import LabResult, LabReview  # noqa: PLC0415

                def make_document(org_id, owner=None):
                    patient = Patient.objects.get(organization_id=org_id) if org_id else None
                    asset = MediaAsset.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        owner=owner,
                        category="lab_report" if org_id else "id_document",
                        purpose="lab_review" if org_id else "prefill",
                        file="documents/verify.png",
                        mime_type="image/png",
                        size_bytes=1,
                        sha256="0" * 64,
                    )
                    extraction = DocumentExtraction.objects.create(
                        asset=asset, organization_id=org_id, owner=owner, purpose=asset.category
                    )
                    return asset, extraction, patient

                verifier = User.objects.create_user(email="verifier@rls-verify.test", password=PASSWORD)
                for org_id in (ours, theirs):
                    asset, extraction, patient = make_document(org_id)
                    review = LabReview.objects.create(
                        organization_id=org_id, patient=patient, document=asset, extraction=extraction, source="staff"
                    )
                    LabResult.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        lab_review=review,
                        source_document=asset,
                        analyte="hemoglobin",
                        value=10,
                        unit="g/dL",
                        collected_on=datetime.date.today(),
                        verified_by=verifier,
                        verified_at=datetime.datetime.now(datetime.UTC),
                    )
                make_document(None, owner=unenrolled)

                # Phase 7: one notification, outbox row and emergency contact per
                # hospital, plus her own pre-enrolment notification and contact
                # (no hospital) that no hospital session may see.
                from momcare_platform.core.notifications.models import (  # noqa: PLC0415
                    EmailOutbox,
                    Notification,
                )
                from momcare_platform.core.patients.models import EmergencyContact  # noqa: PLC0415

                for org_id in (ours, theirs):
                    staff_user = User.objects.create_user(
                        email=f"notify-{str(org_id)[:8]}@rls-verify.test", password=PASSWORD, organization_id=org_id
                    )
                    Notification.objects.create(
                        organization_id=org_id, recipient=staff_user, notification_type="alert_raised", message="x"
                    )
                    EmailOutbox.objects.create(
                        organization_id=org_id,
                        target_kind="alert",
                        target_id=uuid.uuid4(),
                        audience="staff",
                        dedupe_key=f"verify:{org_id}",
                        status="skipped_disabled",
                    )
                    EmergencyContact.objects.create(
                        organization_id=org_id,
                        patient=Patient.objects.get(organization_id=org_id),
                        name="Verify Contact",
                        relation="Husband",
                        phone="03000000000",
                        is_primary=True,
                    )
                Notification.objects.create(
                    recipient=unenrolled, notification_type="document_extraction_ready", message="x"
                )
                EmergencyContact.objects.create(
                    user=unenrolled, name="Verify Contact", relation="Sister", phone="03000000001", is_primary=True
                )

                # Phase 8: one row of every clinical-workflow table per
                # hospital, hung off the pregnancy and plan made above.
                from momcare_platform.core.staff.models import Staff  # noqa: PLC0415
                from momcare_platform.modules.pregnancy.adherence import models as adh  # noqa: PLC0415
                from momcare_platform.modules.pregnancy.appointments import models as appt  # noqa: PLC0415
                from momcare_platform.modules.pregnancy.guidance.models import PatientInstruction  # noqa: PLC0415
                from momcare_platform.modules.pregnancy.symptoms.models import SymptomReport  # noqa: PLC0415

                for org_id in (ours, theirs):
                    patient = Patient.objects.get(organization_id=org_id)
                    pregnancy = Pregnancy.objects.filter(patient=patient).first()
                    plan = cp.CarePlan.objects.filter(pregnancy=pregnancy).first()
                    medication = cp.CarePlanMedication.objects.filter(care_plan=plan).first()
                    clinician = User.objects.create_user(
                        email=f"clinician-{str(org_id)[:8]}@rls-verify.test", password=PASSWORD, organization_id=org_id
                    )
                    staff = Staff.objects.create(user=clinician, employee_id=f"V8-{str(org_id)[:8]}")
                    location = Location.objects.filter(organization_id=org_id).first()
                    today = datetime.date.today()
                    now = datetime.datetime.now(datetime.UTC)
                    SymptomReport.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        signs=["fever"],
                        severity="urgent",
                        reported_by=clinician,
                    )
                    schedule = adh.MedicationSchedule.objects.create(
                        organization_id=org_id,
                        pregnancy=pregnancy,
                        medication=medication,
                        times=["08:00"],
                        start_date=today,
                        created_by=clinician,
                        updated_by=clinician,
                    )
                    adh.MedicationDose.objects.create(
                        organization_id=org_id,
                        schedule=schedule,
                        pregnancy=pregnancy,
                        scheduled_date=today,
                        slot="08:00",
                    )
                    adh.MedicationMissedFlag.objects.create(
                        organization_id=org_id, pregnancy=pregnancy, first_missed_day=today
                    )
                    adh.ExerciseLog.objects.create(
                        organization_id=org_id,
                        pregnancy=pregnancy,
                        care_plan=plan,
                        item_key="walking",
                        log_date=today,
                        logged_by=clinician,
                    )
                    slot = appt.AvailabilitySlot.objects.create(
                        organization_id=org_id,
                        location=location,
                        staff=staff,
                        starts_at=now + datetime.timedelta(days=1),
                        ends_at=now + datetime.timedelta(days=1, hours=1),
                        created_by=clinician,
                    )
                    appt.Appointment.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        slot=slot,
                        location=location,
                        staff=staff,
                        appointment_type="anc_visit",
                        starts_at=slot.starts_at,
                        ends_at=slot.ends_at,
                        booked_by=clinician,
                    )
                    PatientInstruction.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        category="diet_note",
                        text="x",
                        created_by=clinician,
                    )
                    # Phase 14: one food entry and one meal photo per hospital
                    # (the photo reuses this hospital's Phase 6 document, so the
                    # media_mediaasset count below stays one per hospital).
                    from momcare_platform.modules.pregnancy.nutrition import models as nut  # noqa: PLC0415

                    meal_photo = nut.MealPhoto.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        asset=MediaAsset.objects.filter(organization_id=org_id).first(),
                        engine="none",
                        log_date=today,
                        uploaded_by=clinician,
                    )
                    nut.MealEntry.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        log_date=today,
                        meal_slot="lunch",
                        source="photo",
                        provider="local",
                        food_name="Lentils",
                        photo=meal_photo,
                        logged_by=clinician,
                    )
                    nut.HydrationEntry.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        log_date=today,
                        amount_ml=250,
                        logged_by=clinician,
                    )
                    # Phase 16: one antenatal visit, one feature switch and one
                    # AI usage row per hospital.
                    from momcare_platform.core.ai.models import AIUsageEvent  # noqa: PLC0415
                    from momcare_platform.core.organization.models import ModuleRegistry  # noqa: PLC0415
                    from momcare_platform.modules.pregnancy.visits.models import ClinicalVisit  # noqa: PLC0415

                    ClinicalVisit.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        location=location,
                        visited_at=now,
                        recorded_by=clinician,
                    )
                    ModuleRegistry.objects.create(
                        organization_id=org_id, module_key="nutrition", display_name="Daily food log", is_active=False
                    )
                    AIUsageEvent.objects.create(organization_id=org_id, feature="summary", model="verify", ok=True)
                    # Phase 17: one reminder action, task, handover and handover
                    # item per hospital.
                    from momcare_platform.modules.pregnancy.clinical_tasks.models import (  # noqa: PLC0415
                        ClinicalTask,
                        HandoverItem,
                        ShiftHandover,
                    )
                    from momcare_platform.modules.pregnancy.reminders.models import (  # noqa: PLC0415
                        ClinicalReminderAction,
                    )

                    ClinicalReminderAction.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        code="ifa_counselling",
                        action="done",
                        done_on=today,
                        recorded_by=clinician,
                    )
                    ClinicalTask.objects.create(
                        organization_id=org_id,
                        location=location,
                        patient=patient,
                        pregnancy=pregnancy,
                        patient_name="Verify",
                        title="Recheck BP",
                        created_by=clinician,
                    )
                    handover = ShiftHandover.objects.create(
                        organization_id=org_id,
                        location=location,
                        from_staff=staff,
                        shift_start=now - datetime.timedelta(hours=8),
                        shift_end=now,
                    )
                    HandoverItem.objects.create(
                        organization_id=org_id, handover=handover, patient=patient, patient_name="Verify"
                    )
                    # Phase 18: one birth record, newborn, screening, follow-up
                    # and printout per hospital (rows written directly: no
                    # alert, no PDF build needed to probe the policies).
                    from momcare_platform.modules.pregnancy.delivery.models import (  # noqa: PLC0415
                        BirthRecord,
                        Newborn,
                    )
                    from momcare_platform.modules.pregnancy.mental_health.models import (  # noqa: PLC0415
                        MentalHealthScreening,
                        ScreeningFollowUp,
                    )
                    from momcare_platform.modules.pregnancy.reports.models import PatientPrintout  # noqa: PLC0415

                    birth = BirthRecord.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        delivered_at=now - datetime.timedelta(hours=6),
                        place="this_facility",
                        mode="spontaneous_vaginal",
                        recorded_by=clinician,
                    )
                    Newborn.objects.create(
                        organization_id=org_id, pregnancy=pregnancy, birth_record=birth, outcome="live_birth"
                    )
                    screening = MentalHealthScreening.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        phase="postnatal",
                        instrument="phq9",
                        mode="interview",
                        answers=[2] * 9,
                        total_score=18,
                        self_harm_item_score=2,
                        submitted_by=clinician,
                        completed_at=now,
                    )
                    ScreeningFollowUp.objects.create(
                        organization_id=org_id,
                        pregnancy=pregnancy,
                        screening=screening,
                        outcome="contacted",
                        recorded_by=clinician,
                    )
                    PatientPrintout.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        kind="antenatal_card",
                        requested_by=clinician,
                    )
                    # Phase 19: one movement log, contraction session and birth
                    # plan per hospital (rows written directly: no alert needed).
                    from momcare_platform.modules.pregnancy.companion.models import (  # noqa: PLC0415
                        BirthPlan,
                        ContractionSession,
                        FetalMovementLog,
                    )

                    FetalMovementLog.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        started_at=now,
                        pattern="as_usual",
                        logged_by=clinician,
                    )
                    ContractionSession.objects.create(
                        organization_id=org_id,
                        patient=patient,
                        pregnancy=pregnancy,
                        started_at=now,
                        ended_at=now,
                        logged_by=clinician,
                    )
                    BirthPlan.objects.create(
                        user=clinician, organization_id=org_id, patient=patient, pregnancy=pregnancy
                    )
                # Phase 9: one review decision per hospital (tenant table), and
                # the platform-only tables: an audit row naming hospital A, a
                # TOTP device and a recovery code. No hospital session may see
                # any of the platform-only rows, not even hospital A's.
                from momcare_platform.core.organization.models import OrganizationDecision  # noqa: PLC0415
                from momcare_platform.core.platform_admin.models import PlatformAuditLog  # noqa: PLC0415
                from momcare_platform.core.users.models import MFARecoveryCode, TOTPDevice  # noqa: PLC0415

                for org_id in (ours, theirs):
                    OrganizationDecision.objects.create(
                        organization_id=org_id, action="approve", from_status="pending", to_status="approved"
                    )
                PlatformAuditLog.objects.create(
                    action="hospital.approve", target_type="organization", target_id=str(ours), organization_id=ours
                )
                totp_owner = User.objects.create_user(email="totp@rls-verify.test", password=PASSWORD)
                TOTPDevice.objects.create(user=totp_owner, secret="JBSWY3DPEHPK3PXP")
                MFARecoveryCode.objects.create(user=totp_owner, code_hash="0" * 64)
                # Phase 16: a sign-in event of hospital A's account (platform-only
                # table) and a platform-side AI call (no hospital).
                from momcare_platform.core.ai.models import AIUsageEvent  # noqa: PLC0415
                from momcare_platform.core.users.models import AuthEvent  # noqa: PLC0415

                AuthEvent.objects.create(kind="login_succeeded", user_id=our_user_id, role="nurse", portal="hospital")
                # Phase 19: a birth-plan draft on an account no hospital has yet.
                from momcare_platform.modules.pregnancy.companion.models import BirthPlan as _Draft  # noqa: PLC0415

                _Draft.objects.create(user_id=our_user_id)
                AIUsageEvent.objects.create(organization=None, feature="template_enhance", model="verify", ok=True)

                # Phase 10A: two NGOs, each with one row in every NGO table and
                # one NGO-owned band; NGO A's band is lent to hospital A.
                from momcare_platform.core.geo.models import AdminArea  # noqa: PLC0415
                from momcare_platform.core.ngo.models import (  # noqa: PLC0415
                    Ngo,
                    NgoDocument,
                    NgoInfoRequest,
                    NgoServiceArea,
                )
                from momcare_platform.modules.pregnancy.bands.models import (  # noqa: PLC0415
                    BandApplication,
                    BandEvent,
                    BandLoan,
                    NgoTask,
                )

                province = AdminArea.objects.filter(country_id="PK", level=1).first()

                def make_ngo(tag: str):
                    ngo = Ngo.objects.create(
                        name=f"Verify NGO {tag}",
                        email=f"ngo-{tag}@rls-verify.test",
                        phone="0421234567",
                        admin1=province,
                        address="1 Road",
                        registration_authority="Other",
                        registration_type="Other",
                        registration_number=f"V-{tag}",
                        registration_date=datetime.date(2015, 1, 1),
                        rep_name="Rep",
                        rep_national_id="35202-1234567-1",
                        rep_designation="Director",
                        rep_email=f"rep-{tag}@rls-verify.test",
                        rep_phone="03001234567",
                        status="verified",
                        band_code=f"V{tag}{SCRATCH_DB[-4:]}",
                    )
                    member = User.objects.create_user(
                        email=f"member-{tag}@rls-verify.test", password=PASSWORD, ngo=ngo
                    )
                    asset = MediaAsset.objects.create(
                        category="ngo_document",
                        purpose="record",
                        file="documents/verify-ngo.png",
                        mime_type="image/png",
                        size_bytes=1,
                        sha256="0" * 64,
                    )
                    NgoDocument.objects.create(ngo=ngo, doc_type="registration_certificate", asset=asset)
                    NgoInfoRequest.objects.create(ngo=ngo, message="x")
                    NgoServiceArea.objects.create(ngo=ngo, country_code="PK", admin1=province)
                    band = Device.objects.create(
                        owner_ngo=ngo, serial_number=f"VERIFY-NGO-{tag}-{SCRATCH_DB[-4:]}", ngo_status="in_stock"
                    )
                    BandEvent.objects.create(ngo=ngo, device=band, event_type="added")
                    application = BandApplication.objects.create(
                        ngo=ngo,
                        source="mother_app",
                        applicant_user=unenrolled,
                        applicant_name="Verify Mother",
                        country_code="PK",
                        admin1=province,
                    )
                    BandLoan.objects.create(
                        ngo=ngo,
                        device=band,
                        application=application,
                        borrower_kind="hospital",
                        borrower_organization_id=ours,
                    )
                    NgoTask.objects.create(
                        ngo=ngo,
                        task_type="band_offline",
                        device=band,
                        title="x",
                        due_at=datetime.datetime.now(datetime.UTC),
                    )
                    return ngo.id, band, member

                ngo_a, ngo_band_a, member_a = make_ngo("A")
                ngo_b, _ngo_band_b, _member_b = make_ngo("B")
                Device.objects.filter(pk=ngo_band_a.pk).update(loaned_organization_id=ours)

                # Phase 10B: emergency cases in three states, each NGO's fleet
                # and outreach rows, a coordination note and an NGO member's
                # notification.
                from momcare_platform.modules.pregnancy.emergencies.models import (  # noqa: PLC0415
                    Ambulance,
                    CoordinationNote,
                    EmergencyAccessGrant,
                    EmergencyCase,
                    EmergencyContact,
                    EmergencyEvent,
                    EmergencyOffer,
                )
                from momcare_platform.modules.pregnancy.outreach.models import (  # noqa: PLC0415
                    HealthCamp,
                    Programme,
                )

                now = datetime.datetime.now(datetime.UTC)
                for ngo_id in (ngo_a, ngo_b):
                    Ambulance.objects.create(ngo_id=ngo_id, registration_number="VERIFY-1")
                    HealthCamp.objects.create(
                        ngo_id=ngo_id,
                        title="Verify camp",
                        starts_at=now,
                        ends_at=now + datetime.timedelta(hours=2),
                        admin1=province,
                        address="x",
                    )
                    Programme.objects.create(ngo_id=ngo_id, name="Verify programme", starts_on=now.date())

                def make_case(status: str, *, org, owner, grant: str | None):
                    case = EmergencyCase.objects.create(
                        source="sos",
                        severity="critical",
                        status=status,
                        organization_id=org,
                        owner_ngo_id=owner,
                        location_consent_basis="sos_press",
                    )
                    EmergencyContact.objects.create(case=case, latitude=31.5, longitude=74.3, callback_phone="0300")
                    for ngo_id in (ngo_a, ngo_b):
                        EmergencyOffer.objects.create(case=case, ngo_id=ngo_id)
                    EmergencyEvent.objects.create(case=case, event_type="requested", side="mother")
                    if grant is not None:
                        EmergencyAccessGrant.objects.create(
                            case=case,
                            ngo_id=owner,
                            expires_at=now + datetime.timedelta(hours=1),
                            revoked_at=now if grant == "revoked" else None,
                        )
                    return case

                open_case = make_case("accepted", org=ours, owner=ngo_a, grant="active")
                make_case("requested", org=None, owner=None, grant=None)
                make_case("closed", org=ours, owner=ngo_a, grant="revoked")
                CoordinationNote.objects.create(
                    ngo_id=ngo_a,
                    organization_id=ours,
                    case=open_case,
                    author=member_a,
                    author_name="Member",
                    side="ngo",
                    body="Verify note",
                )
                Notification.objects.create(
                    organization=None,
                    ngo_id=ngo_a,
                    recipient=member_a,
                    notification_type="emergency_requested",
                    message="x",
                )

                # Phase 21: each NGO's community register -- a woman with her
                # consent and its history, a checklist, a home visit with a
                # screening, a survey with one answer -- and a referral from each
                # NGO to "its" hospital (NGO A -> hospital A, NGO B -> hospital
                # B) with its event; hospital A enrolled its referral (the
                # hospital-only link to a patient).
                from momcare_platform.modules.pregnancy.community.models import (  # noqa: PLC0415
                    CommunityConsent,
                    CommunityConsentEvent,
                    CommunityMember,
                    CommunityReferral,
                    CommunityReferralEvent,
                    CommunityReferralLink,
                    HomeVisit,
                    ScreeningResult,
                    VisitChecklist,
                )
                from momcare_platform.modules.pregnancy.outreach.models import Survey, SurveyResponse  # noqa: PLC0415

                for ngo_id, author, hospital_id in ((ngo_a, member_a, ours), (ngo_b, _member_b, theirs)):
                    woman = CommunityMember.objects.create(ngo_id=ngo_id, name="Verify Woman", created_by=author)
                    CommunityConsent.objects.create(
                        ngo_id=ngo_id,
                        member=woman,
                        purpose="community_outreach",
                        status="granted",
                        text_version="2026-12-04",
                        method="verbal",
                        recorded_via="field_app",
                    )
                    CommunityConsentEvent.objects.create(
                        ngo_id=ngo_id,
                        member=woman,
                        purpose="community_outreach",
                        status="granted",
                        text_version="2026-12-04",
                        method="verbal",
                        recorded_via="field_app",
                        recorded_at=now,
                    )
                    VisitChecklist.objects.create(ngo_id=ngo_id, name="Verify checklist", items=[])
                    home_visit = HomeVisit.objects.create(
                        ngo_id=ngo_id, member=woman, worker=author, client_id=uuid.uuid4(), visited_at=now, notes="x"
                    )
                    ScreeningResult.objects.create(
                        ngo_id=ngo_id,
                        member=woman,
                        home_visit=home_visit,
                        worker=author,
                        client_id=uuid.uuid4(),
                        measured_at=now,
                        systolic_bp=120,
                        diastolic_bp=80,
                        level="low",
                    )
                    survey = Survey.objects.create(ngo_id=ngo_id, title="Verify survey", questions=[])
                    SurveyResponse.objects.create(
                        ngo_id=ngo_id, survey=survey, client_id=uuid.uuid4(), respondent_key="x", channel="app"
                    )
                    community_referral = CommunityReferral.objects.create(
                        ngo_id=ngo_id,
                        member=woman,
                        to_organization_id=hospital_id,
                        ngo_name="Verify NGO",
                        hospital_name="Verify Hospital",
                        consent_acknowledged_at=now,
                        consent_text_version="2026-12-04",
                        consent_method="verbal",
                        sent_by=author,
                        sent_by_name="Member",
                        status="enrolled" if hospital_id == ours else "sent",
                    )
                    CommunityReferralEvent.objects.create(referral=community_referral, side="ngo", event_type="sent")
                    if hospital_id == ours:
                        CommunityReferralLink.objects.create(
                            organization_id=ours,
                            referral=community_referral,
                            patient=Patient.objects.filter(organization_id=ours).first(),
                        )

                # Phase 22: each NGO's supplies (an item and a receipt), a crew
                # member with a shift and a training record; and NGO A's fixes --
                # one on a case its ambulance is dispatched on (live grant), one
                # on the closed case (its grant revoked).
                from momcare_platform.modules.pregnancy.emergencies.models import (  # noqa: PLC0415
                    AmbulancePosition,
                    CrewMember,
                    CrewShift,
                    TrainingRecord,
                )
                from momcare_platform.modules.pregnancy.supplies.models import (  # noqa: PLC0415
                    StockMovement,
                    SupplyItem,
                )

                for ngo_id, author in ((ngo_a, member_a), (ngo_b, _member_b)):
                    item = SupplyItem.objects.create(ngo_id=ngo_id, name="Verify IFA", category="ifa_tablets")
                    StockMovement.objects.create(
                        ngo_id=ngo_id, item=item, kind="receive", change=10, recorded_by=author
                    )
                    crew = CrewMember.objects.create(ngo_id=ngo_id, name="Verify Driver", phone="03001234567")
                    CrewShift.objects.create(
                        ngo_id=ngo_id,
                        crew_member=crew,
                        role="driver",
                        starts_at=now,
                        ends_at=now + datetime.timedelta(hours=2),
                    )
                    TrainingRecord.objects.create(
                        ngo_id=ngo_id, crew_member=crew, course="Verify BLS", completed_on=now.date()
                    )
                ambulance_a = Ambulance.objects.get(ngo_id=ngo_a)
                # The Phase 10B open case moves on to dispatched (still owned by NGO
                # A, grant live): no new case, so the counts above stay as they are.
                EmergencyCase.objects.filter(pk=open_case.pk).update(status="dispatched", ambulance=ambulance_a)
                dispatched_case = open_case
                closed_case = EmergencyCase.objects.get(status="closed", owner_ngo_id=ngo_a)
                for minutes, case in ((1, dispatched_case), (2, closed_case)):
                    AmbulancePosition.objects.create(
                        ngo_id=ngo_a,
                        ambulance=ambulance_a,
                        case=case,
                        latitude=31.5,
                        longitude=74.3,
                        recorded_at=now - datetime.timedelta(minutes=minutes),
                        source="crew_app",
                    )

                # Phase 20: a support request from hospital A, hospital B and
                # NGO A, each with a public message; hospital A's also carries a
                # console internal note. A submitted content version too.
                from momcare_platform.core.content.models import ContentVersion  # noqa: PLC0415
                from momcare_platform.core.support.models import SupportMessage, SupportTicket  # noqa: PLC0415

                support_root = User.objects.create_user(email="support-root@rls-verify.test", password=PASSWORD)
                support_rows = {}
                for label, org_id, ngo_id in (("A", ours, None), ("B", theirs, None), ("NGO A", None, ngo_a)):
                    ticket = SupportTicket.objects.create(
                        requester=member_a if ngo_id else _User.objects.get(pk=our_user_id),
                        requester_name="x",
                        requester_email="x@rls-verify.test",
                        requester_role="nurse",
                        organization_id=org_id,
                        ngo_id=ngo_id,
                        tenant_name=label,
                        subject="Verify",
                        category="bug",
                    )
                    SupportMessage.objects.create(
                        ticket=ticket,
                        organization_id=org_id,
                        ngo_id=ngo_id,
                        author=member_a,
                        author_name="x",
                        body="x",
                    )
                    support_rows[label] = ticket
                SupportMessage.objects.create(
                    ticket=support_rows["A"],
                    organization_id=ours,
                    author=support_root,
                    author_name="Root",
                    from_platform=True,
                    is_internal=True,
                    body="internal",
                )
                ContentVersion.objects.create(
                    kind="email_template",
                    key="password_reset",
                    number=1,
                    payload={"subject": "s", "body": "b {links}"},
                    status="submitted",
                    created_by=support_root,
                )

                # Phase 23: a subscription, a draft invoice and a bulk import of
                # each hospital; an admin IP rule (platform-only) and a retention
                # override (no RLS).
                from momcare_platform.core.billing.models import (  # noqa: PLC0415
                    Invoice,
                    Plan,
                    PlusGrant,
                    Subscription,
                )
                from momcare_platform.core.bulk_import.models import ImportJob  # noqa: PLC0415
                from momcare_platform.core.platform_admin.models import (  # noqa: PLC0415
                    PlatformAdminIpRule,
                    RetentionSetting,
                )

                verify_plan = Plan.objects.create(code="verify", name="Verify", monthly_price=1)
                their_user = _User.objects.create_user(
                    email=f"verify-b-{uuid.uuid4().hex[:6]}@example.test", password=None, organization_id=theirs
                )
                for org_id, importer in ((ours, our_user_id), (theirs, their_user.pk)):
                    Subscription.objects.create(organization_id=org_id, plan=verify_plan, status="active")
                    Invoice.objects.create(
                        organization_id=org_id,
                        period_start=datetime.date(2026, 11, 1),
                        period_end=datetime.date(2026, 11, 30),
                    )
                    ImportJob.objects.create(
                        organization_id=org_id,
                        created_by_id=importer,
                        kind="staff",
                        status="validated",
                        file_sha256="0",
                    )
                PlatformAdminIpRule.objects.create(cidr="203.0.113.0/24", label="Verify")
                PlusGrant.objects.create(organization_id=ours, granted_by=their_user, changed_by=their_user)
                RetentionSetting.objects.create(key="auth_events", value=60)

                # Phase 12: one report export and one population insight per
                # hospital (A and B), each belonging to that hospital's user.
                from momcare_platform.modules.pregnancy.reports.models import (  # noqa: PLC0415
                    PopulationInsight,
                    ReportExport,
                )

                their_user_id = _User.objects.create_user(
                    email=f"verify-{uuid.uuid4().hex[:6]}@example.test", password=None, organization_id=theirs
                ).id
                for org_id, owner_id in ((ours, our_user_id), (theirs, their_user_id)):
                    ReportExport.objects.create(
                        organization_id=org_id, requested_by_id=owner_id, report="executive", format="csv"
                    )
                    PopulationInsight.objects.create(organization_id=org_id, user_id=owner_id, day=now.date())

                # Phase 11: a transfer between two further hospitals (so the
                # counts above for A and B are untouched), accepted, then a
                # reading recorded after it. bulk_create: no scoring signal, so
                # no model or AI call from this script.
                from unittest import mock  # noqa: PLC0415

                from momcare_platform.modules.pregnancy.transfers import services as transfers  # noqa: PLC0415
                from momcare_platform.modules.pregnancy.vitals.models import VitalReading  # noqa: PLC0415

                sender_c = make("Verify Hospital C")
                receiver_d = make("Verify Hospital D")
                # Only an approved hospital can be asked to take her on.
                Organization.objects.filter(pk=receiver_d).update(status=Organization.STATUS_APPROVED)
                moving = Patient.objects.select_related("organization", "location").get(organization_id=sender_c)
                moving_pregnancy = Pregnancy.objects.create(patient=moving)
                VitalReading.objects.bulk_create(
                    [VitalReading(pregnancy=moving_pregnancy, source="manual", recorded_at=now, heart_rate=80)]
                )
                # Phase 13: an alert and its event too, so all four tables with
                # a database-derived organization column move (or not) with her.
                from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent  # noqa: PLC0415

                moving_alert = Alert.objects.create(pregnancy=moving_pregnancy, level="high", status="resolved")
                AlertEvent.objects.create(alert=moving_alert, kind="raised")
                c_admin = User.objects.create_user(
                    email="c-admin@rls-verify.test",
                    password=PASSWORD,
                    role=Role.objects.get(code="hospital_admin"),
                    organization_id=sender_c,
                )
                d_admin = User.objects.create_user(
                    email="d-admin@rls-verify.test",
                    password=PASSWORD,
                    role=Role.objects.get(code="hospital_admin"),
                    organization_id=receiver_d,
                )
                transfer = transfers.request_transfer(
                    patient=moving, to_organization_id=receiver_d, reason="relocation", note="", by=c_admin
                )
                with mock.patch("momcare_platform.core.ai.services.schedule_patient_summary"):
                    transfers.accept_transfer(transfer.pk, by=d_admin)
                VitalReading.objects.bulk_create(
                    [
                        VitalReading(
                            pregnancy=moving_pregnancy,
                            source="manual",
                            recorded_at=now + datetime.timedelta(minutes=1),
                            heart_rate=82,
                        )
                    ]
                )
                connections["default"].close()

                # Without --fresh the scratch database is a full TEMPLATE clone, so it carries
                # whatever real data already exists locally - the bypass check
                # below has to compare against that true total, not against
                # the two rows this script itself just added.
                with scratch_admin.cursor() as cur:
                    cur.execute("SELECT count(*) FROM patients_patient")
                    total_patients = cur.fetchone()[0]

                print("\nChecking policies as a role that cannot bypass RLS:")

                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:
                    cur.execute("SELECT count(*) FROM patients_patient")
                    check("never scoped -> sees zero rows (fail closed)", cur.fetchone()[0] == 0)

                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:
                    cur.execute("BEGIN")
                    cur.execute(
                        "SELECT set_config('app.current_org_id', %s, true)",
                        [str(ours)],
                    )
                    cur.execute("SELECT count(*) FROM patients_patient")
                    count = cur.fetchone()[0]
                    cur.execute("COMMIT")
                    check("scoped to hospital A -> sees exactly 1 row", count == 1)

                    care_plan_tables = [
                        # Phase 4: the pre-enrolment row (no hospital) must be
                        # in neither count -- hence exactly 1 when scoped.
                        "patients_patientconsent",
                        "patients_patientconsentevent",
                        "monitoring_databound",
                        "monitoring_databoundchange",
                        # monitoring_device: checked on its own below (Phase 10A
                        # lends hospital A an NGO band, so it sees two rows).
                        "monitoring_deviceevent",
                        # Phase 15: cuff calibration checks.
                        "monitoring_devicecalibrationcheck",
                        # Phase 6: the hospital-less ID upload is in neither count.
                        "media_mediaasset",
                        "media_documentextraction",
                        "labs_labreview",
                        "labs_labresult",
                        # Phase 7: her pre-enrolment notification and contact
                        # (no hospital) are in neither count.
                        "organization_notification",
                        "notifications_emailoutbox",
                        "patients_emergencycontact",
                        # Phase 8: clinical workflows.
                        "symptoms_symptomreport",
                        "adherence_medicationschedule",
                        "adherence_medicationdose",
                        "adherence_medicationmissedflag",
                        "adherence_exerciselog",
                        "appointments_availabilityslot",
                        "appointments_appointment",
                        "guidance_patientinstruction",
                        # Phase 14: her food log and meal photos.
                        "nutrition_mealentry",
                        "nutrition_hydrationentry",
                        "nutrition_mealphoto",
                        # Phase 16: antenatal visits, feature switches, AI usage
                        # (its platform-side NULL-hospital row is in neither count).
                        "visits_clinicalvisit",
                        "organization_moduleregistry",
                        "ai_aiusageevent",
                        # Phase 17: reminder actions, tasks and handovers.
                        "reminders_clinicalreminderaction",
                        "clinical_tasks_clinicaltask",
                        "clinical_tasks_shifthandover",
                        "clinical_tasks_handoveritem",
                        # Phase 18: births, newborns, screenings, follow-ups, printouts.
                        "delivery_birthrecord",
                        "delivery_newborn",
                        "mental_health_mentalhealthscreening",
                        "mental_health_screeningfollowup",
                        "reports_patientprintout",
                        # Phase 19: her app's companions (a birth-plan draft with
                        # no hospital is in neither count).
                        "companion_fetalmovementlog",
                        "companion_contractionsession",
                        "companion_birthplan",
                        # Phase 9: the hospital review history.
                        "organization_organizationdecision",
                        "care_plans_careplan",
                        "care_plans_careplansectionversion",
                        "care_plans_careplanadjustment",
                        "care_plans_careplanmedication",
                        "care_plans_careplannote",
                        "care_plans_careweek",
                        "care_plans_readingadvice",
                        "care_plans_plancorrection",
                        "care_plans_hospitalpreference",
                    ]
                    for table in care_plan_tables:
                        cur.execute("BEGIN")
                        cur.execute("SELECT count(*) FROM " + table)
                        unscoped = cur.fetchone()[0]
                        cur.execute(
                            "SELECT set_config('app.current_org_id', %s, true)",
                            [str(ours)],
                        )
                        cur.execute("SELECT count(*) FROM " + table)
                        scoped = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        check(
                            f"{table}: unscoped sees 0, scoped to hospital A sees only its own 1",
                            (unscoped, scoped) == (0, 1),
                        )

                    cur.execute("BEGIN")
                    cur.execute(
                        "SELECT set_config('app.current_org_id', %s, true)",
                        [str(ours)],
                    )
                    cur.execute(
                        "SELECT name FROM ai_aisummarytemplate ORDER BY name",
                    )
                    template_names = {row[0] for row in cur.fetchall()}
                    cur.execute("COMMIT")
                    check(
                        "scoped to hospital A -> sees its own template AND the platform-tier one, not hospital B's",
                        # Subset, not equality: the scratch clone also carries any
                        # platform-tier template a migration seeded (e.g. the
                        # "Default Summary Template"), which every hospital sees.
                        {"Verify Org Template", "Verify Platform Template"} <= template_names,
                    )

                    # The bug this whole script exists to catch: a custom
                    # session variable can come back as '' rather than NULL
                    # once its SET LOCAL transaction ends.
                    cur.execute("BEGIN")
                    cur.execute("SELECT count(*) FROM patients_patient")
                    leaked = cur.fetchone()[0]
                    cur.execute("COMMIT")
                    check("variable does not leak into the next transaction", leaked == 0)

                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:
                    cur.execute("BEGIN")
                    cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                    cur.execute("SELECT count(*) FROM patients_patient")
                    count = cur.fetchone()[0]
                    cur.execute("COMMIT")
                    check(
                        f"bypass flag -> sees every hospital's rows ({total_patients} total)",
                        count == total_patients,
                    )

                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:
                    cur.execute("BEGIN")
                    cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                    cur.execute("SELECT count(*) FROM patients_patientconsent WHERE organization_id IS NULL")
                    pre_enrolment_rows = cur.fetchone()[0]
                    cur.execute("COMMIT")
                    check("a pre-enrolment consent is reachable only through the bypass", pre_enrolment_rows >= 1)

                # Phase 6: her own ID upload (no hospital) -- invisible to a
                # hospital session, reachable through the bypass her views use.
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:
                    cur.execute("BEGIN")
                    cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(ours)])
                    cur.execute("SELECT count(*) FROM media_mediaasset WHERE organization_id IS NULL")
                    as_hospital = cur.fetchone()[0]
                    cur.execute("COMMIT")
                    cur.execute("BEGIN")
                    cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                    cur.execute("SELECT count(*) FROM media_mediaasset WHERE organization_id IS NULL")
                    as_bypass = cur.fetchone()[0]
                    cur.execute("COMMIT")
                    check(
                        "her hospital-less ID upload: hidden from a hospital session, reachable through the bypass",
                        as_hospital == 0 and as_bypass >= 1,
                    )
                    cur.execute(
                        "SELECT relrowsecurity FROM pg_class WHERE relname = 'users_authsession'",
                    )
                    check(
                        "users_authsession has no RLS by design (user-scoped in the app)",
                        cur.fetchone()[0] is False,
                    )
                    cur.execute(
                        "SELECT relrowsecurity FROM pg_class WHERE relname = 'monitoring_devicemodelvalidation'"
                    )
                    check(
                        "monitoring_devicemodelvalidation has no RLS by design (platform reference data, aggregates)",
                        cur.fetchone()[0] is False,
                    )
                    cur.execute("SELECT relrowsecurity FROM pg_class WHERE relname = 'guidance_pregnancytip'")
                    check(
                        "guidance_pregnancytip has no RLS by design (platform content, the same for every hospital)",
                        cur.fetchone()[0] is False,
                    )
                    cur.execute(
                        "SELECT relrowsecurity FROM pg_class WHERE relname = 'notifications_notificationpreference'",
                    )
                    check(
                        "notifications_notificationpreference has no RLS by design (one person's own choices)",
                        cur.fetchone()[0] is False,
                    )
                    # Phase 19: a family grant names two accounts and a list of
                    # view names, nothing clinical; every query filters on one
                    # of the two accounts (design 4.1).
                    cur.execute("SELECT relrowsecurity FROM pg_class WHERE relname = 'family_familyaccessgrant'")
                    check(
                        "family_familyaccessgrant has no RLS by design (user-keyed, filtered on her or the follower)",
                        cur.fetchone()[0] is False,
                    )
                    for table in (
                        "organization_notification",
                        "patients_emergencycontact",
                        "ai_aiusageevent",
                        # Phase 19: her birth-plan draft before enrolment.
                        "companion_birthplan",
                    ):
                        cur.execute("BEGIN")
                        cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(ours)])
                        cur.execute("SELECT count(*) FROM " + table + " WHERE organization_id IS NULL")
                        as_hospital = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        cur.execute("BEGIN")
                        cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                        cur.execute("SELECT count(*) FROM " + table + " WHERE organization_id IS NULL")
                        as_bypass = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        check(
                            f"{table}: her pre-enrolment row is hidden from a hospital session, reachable by bypass",
                            as_hospital == 0 and as_bypass >= 1,
                        )

                # Phase 9: the platform-only tables -- zero rows unscoped AND
                # scoped to a hospital (even the hospital a row names), every
                # row through the bypass; and append-only even for the bypass.
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:
                    for table in (
                        "platform_admin_platformauditlog",
                        "users_totpdevice",
                        "users_mfarecoverycode",
                        # Phase 16: sign-in events.
                        "users_authevent",
                    ):
                        cur.execute("BEGIN")
                        cur.execute("SELECT count(*) FROM " + table)
                        unscoped = cur.fetchone()[0]
                        cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(ours)])
                        cur.execute("SELECT count(*) FROM " + table)
                        scoped = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        cur.execute("BEGIN")
                        cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                        cur.execute("SELECT count(*) FROM " + table)
                        bypassed = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        check(
                            f"{table}: platform-only -- unscoped 0, hospital A 0, bypass sees its rows",
                            unscoped == 0 and scoped == 0 and bypassed >= 1,
                        )
                    # Phase 16: sign-in events are append-only too (UPDATE refused;
                    # DELETE stays open for the 90-day prune).
                    refused = False
                    try:
                        cur.execute("BEGIN")
                        cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                        cur.execute("UPDATE users_authevent SET reason = 'rewritten'")
                    except psycopg.errors.InsufficientPrivilege:
                        refused = True
                    conn.rollback()
                    check("users_authevent: append-only, an UPDATE is refused even through the bypass", refused)
                    # Phase 17: the reminder history is append-only too, except the
                    # one change a transfer makes (its organization_id).
                    for statement in (
                        "UPDATE reminders_clinicalreminderaction SET note = 'rewritten'",
                        "DELETE FROM reminders_clinicalreminderaction",
                    ):
                        refused = False
                        try:
                            cur.execute("BEGIN")
                            cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                            cur.execute(statement)
                        except psycopg.errors.InsufficientPrivilege:
                            refused = True
                        conn.rollback()
                        check(
                            f"reminders_clinicalreminderaction: refused even through the bypass: {statement}", refused
                        )
                    cur.execute("BEGIN")
                    cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                    cur.execute(
                        "UPDATE reminders_clinicalreminderaction SET organization_id = %s WHERE organization_id = %s",
                        [str(theirs), str(ours)],
                    )
                    moved = cur.rowcount
                    conn.rollback()
                    check("reminders_clinicalreminderaction: a transfer's tenant move is allowed (bypass)", moved == 1)
                    # Phase 18: her screening answers and their follow-ups are
                    # append-only the same way (a transfer may move them).
                    for table, column in (
                        ("mental_health_mentalhealthscreening", "total_score = 0"),
                        ("mental_health_screeningfollowup", "outcome = 'declined'"),
                    ):
                        for statement in (f"UPDATE {table} SET {column}", f"DELETE FROM {table}"):
                            refused = False
                            try:
                                cur.execute("BEGIN")
                                cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                                cur.execute(statement)
                            except psycopg.errors.InsufficientPrivilege:
                                refused = True
                            conn.rollback()
                            check(f"{table}: refused even through the bypass: {statement}", refused)
                        cur.execute("BEGIN")
                        cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                        cur.execute(
                            f"UPDATE {table} SET organization_id = %s WHERE organization_id = %s",
                            [str(theirs), str(ours)],
                        )
                        moved = cur.rowcount
                        conn.rollback()
                        check(f"{table}: a transfer's tenant move is allowed (bypass)", moved == 1)
                    for table in ("platform_admin_platformauditlog", "organization_organizationdecision"):
                        refused = False
                        try:
                            cur.execute("BEGIN")
                            cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                            cur.execute("UPDATE " + table + " SET note = 'rewritten'")
                        except psycopg.errors.InsufficientPrivilege:
                            refused = True
                        conn.rollback()
                        check(f"{table}: append-only, an UPDATE is refused even through the bypass", refused)

                # Phase 10A: the NGO tenant on its own variable, app.current_ngo_id.
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:
                    ngo_tables = [
                        "ngo_ngo",
                        "ngo_ngodocument",
                        "ngo_ngoinforequest",
                        "ngo_ngoservicearea",
                        "bands_bandapplication",
                        "bands_bandloan",
                        "bands_bandevent",
                        "bands_ngotask",
                    ]
                    for table in ngo_tables:
                        cur.execute("BEGIN")
                        cur.execute("SELECT count(*) FROM " + table)
                        unscoped = cur.fetchone()[0]
                        cur.execute("SELECT set_config('app.current_ngo_id', %s, true)", [str(ngo_a)])
                        cur.execute("SELECT count(*) FROM " + table)
                        scoped = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        cur.execute("BEGIN")
                        cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(ours)])
                        cur.execute("SELECT count(*) FROM " + table)
                        as_hospital = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        check(
                            f"{table}: unscoped 0, NGO A sees only its own 1, a hospital session 0",
                            (unscoped, scoped, as_hospital) == (0, 1, 0),
                        )
                    # The hard data rule: an NGO session reads zero rows of every
                    # hospital-only table (every policy on app.current_org_id).
                    cur.execute(
                        "SELECT DISTINCT tablename FROM pg_policies WHERE schemaname = 'public' "
                        "AND qual LIKE '%current_org_id%' AND qual NOT LIKE '%current_ngo_id%' "
                        "AND tablename <> 'ai_aisummarytemplate'"
                    )
                    hospital_tables = [row[0] for row in cur.fetchall()]
                    leaked = []
                    for table in hospital_tables:
                        cur.execute("BEGIN")
                        cur.execute("SELECT set_config('app.current_ngo_id', %s, true)", [str(ngo_a)])
                        cur.execute("SELECT count(*) FROM " + table)
                        if cur.fetchone()[0]:
                            leaked.append(table)
                        cur.execute("COMMIT")
                    check(
                        f"an NGO session reads zero rows of all {len(hospital_tables)} hospital tables",
                        leaked == [] and "patients_patient" in hospital_tables,
                    )
                    cur.execute("BEGIN")
                    cur.execute("SELECT set_config('app.current_ngo_id', %s, true)", [str(ngo_a)])
                    cur.execute("SELECT count(*) FROM monitoring_device")
                    ngo_bands = cur.fetchone()[0]
                    cur.execute("SELECT count(*) FROM users_user")
                    ngo_users = cur.fetchone()[0]
                    cur.execute("COMMIT")
                    check("monitoring_device: NGO A sees exactly its own band", ngo_bands == 1)
                    check("users_user: NGO A sees exactly its own member", ngo_users == 1)
                    cur.execute("BEGIN")
                    cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(ours)])
                    cur.execute("SELECT count(*) FROM monitoring_device WHERE owner_ngo_id IS NOT NULL")
                    lent_to_us = cur.fetchone()[0]
                    cur.execute("COMMIT")
                    check("monitoring_device: hospital A sees the one NGO band lent to it", lent_to_us == 1)
                    cur.execute("BEGIN")
                    cur.execute("SELECT count(*) FROM monitoring_device")
                    unscoped_devices = cur.fetchone()[0]
                    cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(ours)])
                    cur.execute("SELECT count(*) FROM monitoring_device WHERE owner_ngo_id IS NULL")
                    own_devices = cur.fetchone()[0]
                    cur.execute("COMMIT")
                    check(
                        "monitoring_device: unscoped sees 0, hospital A sees only its own hospital band",
                        (unscoped_devices, own_devices) == (0, 1),
                    )

                # Phase 10B: routing, the access grant, coordination notes.
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:

                    def seen(table: str, *, org=None, ngo=None, where: str = "") -> int:
                        cur.execute("BEGIN")
                        if org is not None:
                            cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org)])
                        if ngo is not None:
                            cur.execute("SELECT set_config('app.current_ngo_id', %s, true)", [str(ngo)])
                        cur.execute("SELECT count(*) FROM " + table + " " + where)
                        n = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        return n

                    contact = "emergencies_emergencycontact"
                    check(
                        f"{contact}: only the owner's active grant opens it (NGO A 1, NGO B 0, unscoped 0); "
                        "the closed case's location is gone",
                        (seen(contact, ngo=ngo_a), seen(contact, ngo=ngo_b), seen(contact)) == (1, 0, 0),
                    )
                    check(f"{contact}: hospital A sees its two cases' rows", seen(contact, org=ours) == 2)
                    case_table = "emergencies_emergencycase"
                    check(
                        f"{case_table}: NGO A owns two + one offered; NGO B only the still-requested one; "
                        "hospital A its two; hospital B none; unscoped none",
                        (
                            seen(case_table, ngo=ngo_a),
                            seen(case_table, ngo=ngo_b),
                            seen(case_table, org=ours),
                            seen(case_table, org=theirs),
                            seen(case_table),
                        )
                        == (3, 1, 2, 0, 0),
                    )
                    check(
                        "emergencies_emergencyevent: follows its case (NGO B sees one, NGO A three)",
                        (seen("emergencies_emergencyevent", ngo=ngo_b), seen("emergencies_emergencyevent", ngo=ngo_a))
                        == (1, 3),
                    )
                    for table in (
                        "emergencies_ambulance",
                        "outreach_healthcamp",
                        "outreach_programme",
                    ):
                        check(
                            f"{table}: unscoped 0, NGO A only its own 1, a hospital session 0",
                            (seen(table), seen(table, ngo=ngo_a), seen(table, org=ours)) == (0, 1, 0),
                        )
                    note = "emergencies_coordinationnote"
                    check(
                        f"{note}: exactly its two tenants (NGO A 1, hospital A 1, NGO B 0, hospital B 0, unscoped 0)",
                        (
                            seen(note, ngo=ngo_a),
                            seen(note, org=ours),
                            seen(note, ngo=ngo_b),
                            seen(note, org=theirs),
                            seen(note),
                        )
                        == (1, 1, 0, 0, 0),
                    )
                    notification = "organization_notification"
                    check(
                        f"{notification}: an NGO member's row is its NGO's only, never a hospital's",
                        (
                            seen(notification, ngo=ngo_a, where="WHERE ngo_id IS NOT NULL"),
                            seen(notification, ngo=ngo_b, where="WHERE ngo_id IS NOT NULL"),
                            seen(notification, org=ours, where="WHERE ngo_id IS NOT NULL"),
                        )
                        == (1, 0, 0),
                    )

                # Phase 12: an export or an insight is its hospital's only.
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:

                    def seen12(table: str, *, org=None) -> int:
                        cur.execute("BEGIN")
                        if org is not None:
                            cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org)])
                        cur.execute("SELECT count(*) FROM " + table)
                        n = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        return n

                    for table in ("reports_reportexport", "reports_populationinsight"):
                        check(
                            f"{table}: A sees its 1, B its 1, unscoped 0 (fail closed)",
                            (seen12(table, org=ours), seen12(table, org=theirs), seen12(table)) == (1, 1, 0),
                        )

                # Phase 11: the transfer is the two hospitals'; the sender keeps
                # only its frozen copy and sees nothing of her live record --
                # not even the reading recorded after the transfer.
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:

                    def seen11(table: str, *, org=None, where: str = "") -> int:
                        cur.execute("BEGIN")
                        if org is not None:
                            cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org)])
                        cur.execute("SELECT count(*) FROM " + table + " " + where)
                        n = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        return n

                    for table in ("transfers_patienttransfer", "transfers_patienttransferevent"):
                        check(
                            f"{table}: exactly the two hospitals in it (C and D see it; A and unscoped none)",
                            seen11(table, org=sender_c) > 0
                            and seen11(table, org=sender_c) == seen11(table, org=receiver_d)
                            and (seen11(table, org=ours), seen11(table)) == (0, 0),
                        )
                    for table in ("transfers_transferredpatientsnapshot", "transfers_transfersnapshotitem"):
                        check(
                            f"{table}: the sender's copy is the sender's only (C 1, D 0, A 0, unscoped 0)",
                            (
                                seen11(table, org=sender_c),
                                seen11(table, org=receiver_d),
                                seen11(table, org=ours),
                                seen11(table),
                            )
                            == (1, 0, 0, 0),
                        )
                    by_pregnancy = f"WHERE pregnancy_id = '{moving_pregnancy.pk}'"
                    check(
                        "after a transfer the sender sees none of her readings, the receiver all (old and new)",
                        (
                            seen11("monitoring_vitalreading", org=sender_c, where=by_pregnancy),
                            seen11("monitoring_vitalreading", org=receiver_d, where=by_pregnancy),
                        )
                        == (0, 2),
                    )
                    check(
                        "after a transfer her patient row is the receiver's only",
                        (
                            seen11("patients_patient", org=sender_c, where=f"WHERE id = '{moving.pk}'"),
                            seen11("patients_patient", org=receiver_d, where=f"WHERE id = '{moving.pk}'"),
                        )
                        == (0, 1),
                    )

                # Phase 13: the four hottest tables compare a database-derived
                # organization_id instead of joining 3-4 tables per row. The
                # policy must still be fail closed, and the copy must follow her.
                hot = ("monitoring_vitalreading", "monitoring_riskassessment", "alerts_alert", "alerts_alertevent")
                with scratch_admin.cursor() as cur:
                    cur.execute(
                        "SELECT tablename, qual FROM pg_policies WHERE policyname = 'tenant_isolation' "
                        "AND tablename = ANY(%s)",
                        [list(hot)],
                    )
                    quals = dict(cur.fetchall())
                    cur.execute(
                        "SELECT tgrelid::regclass::text, tgname FROM pg_trigger WHERE NOT tgisinternal "
                        "AND tgname IN ('derive_organization', 'cascade_tenant_columns')"
                    )
                    triggers = set(cur.fetchall())
                    cur.execute(
                        "SELECT count(*) FROM monitoring_vitalreading r JOIN patients_pregnancy pr "
                        "ON pr.id = r.pregnancy_id JOIN patients_patient p ON p.id = pr.patient_id "
                        "JOIN locations_location l ON l.id = p.location_id "
                        "WHERE r.organization_id IS DISTINCT FROM l.organization_id"
                    )
                    drifted = cur.fetchone()[0]
                check(
                    "hot tables: each policy compares organization_id directly (no join)",
                    set(quals) == set(hot)
                    and all(q.startswith("((organization_id = ") and "JOIN" not in q.upper() for q in quals.values()),
                )
                check(
                    "hot tables: a derive trigger on all four, the cascade on patients and pregnancies",
                    {(t, "derive_organization") for t in hot}
                    | {
                        ("patients_patient", "cascade_tenant_columns"),
                        ("patients_pregnancy", "cascade_tenant_columns"),
                    }
                    <= triggers,
                )
                check("no reading's organization_id differs from its pregnancy chain", drifted == 0)
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:

                    def seen13(table: str, *, org=None, where: str = "") -> int:
                        cur.execute("BEGIN")
                        if org is not None:
                            cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org)])
                        cur.execute("SELECT count(*) FROM " + table + " " + where)
                        n = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        return n

                    for table in hot:
                        check(f"{table}: unscoped session sees 0 rows (fail closed)", seen13(table) == 0)
                    by_alert = f"WHERE alert_id = '{moving_alert.pk}'"
                    check(
                        "after a transfer her alert and its event are the receiver's only",
                        (
                            seen13("alerts_alert", org=sender_c, where=f"WHERE id = '{moving_alert.pk}'"),
                            seen13("alerts_alert", org=receiver_d, where=f"WHERE id = '{moving_alert.pk}'"),
                            seen13("alerts_alertevent", org=sender_c, where=by_alert),
                            seen13("alerts_alertevent", org=receiver_d, where=by_alert) > 0,
                        )
                        == (0, 1, 0, True),
                    )

                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:
                    cur.execute("BEGIN")
                    raised = False
                    try:
                        cur.execute("SET LOCAL app.current_org_id = 'not-a-uuid'")
                        cur.execute("SELECT count(*) FROM patients_patient")
                    except psycopg.errors.InvalidTextRepresentation:
                        raised = True
                    conn.rollback()
                    check("a malformed org id errors, not silently ignored", raised)

                # Phase 20: support requests are their tenant's only (a hospital
                # or an NGO), an internal note only the bypass's; messages are
                # append-only except a redaction; content versions are platform
                # content (no RLS) and immutable once submitted.
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:

                    def seen20(table: str, *, org=None, ngo=None, bypass=False, where: str = "") -> int:
                        cur.execute("BEGIN")
                        if org is not None:
                            cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org)])
                        if ngo is not None:
                            cur.execute("SELECT set_config('app.current_ngo_id', %s, true)", [str(ngo)])
                        if bypass:
                            cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                        cur.execute("SELECT count(*) FROM " + table + " " + where)
                        n = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        return n

                    ticket_table = "support_supportticket"
                    check(
                        f"{ticket_table}: unscoped 0; hospital A 1, hospital B 1, NGO A 1 (its own); bypass all 3",
                        (
                            seen20(ticket_table),
                            seen20(ticket_table, org=ours),
                            seen20(ticket_table, org=theirs),
                            seen20(ticket_table, ngo=ngo_a),
                            seen20(ticket_table, ngo=ngo_b),
                            seen20(ticket_table, bypass=True),
                        )
                        == (0, 1, 1, 1, 0, 3),
                    )
                    message_table = "support_supportmessage"
                    check(
                        f"{message_table}: hospital A sees its public message only (never the internal note); "
                        "NGO A its own; unscoped 0; the bypass reads the note",
                        (
                            seen20(message_table),
                            seen20(message_table, org=ours),
                            seen20(message_table, org=ours, where="WHERE is_internal"),
                            seen20(message_table, ngo=ngo_a),
                            seen20(message_table, bypass=True, where="WHERE is_internal"),
                        )
                        == (0, 1, 0, 1, 1),
                    )
                    for statement in (
                        "UPDATE support_supportmessage SET body = 'rewritten'",
                        "DELETE FROM support_supportmessage",
                        "UPDATE content_contentversion SET payload = '{}'::jsonb",
                        "DELETE FROM content_contentversion",
                    ):
                        refused = False
                        try:
                            cur.execute("BEGIN")
                            cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                            cur.execute(statement)
                        except psycopg.errors.InsufficientPrivilege:
                            refused = True
                        conn.rollback()
                        check(f"refused even through the bypass: {statement}", refused)
                    cur.execute("BEGIN")
                    cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                    cur.execute(
                        "UPDATE support_supportmessage SET body = 'redacted', redacted_at = now(), "
                        "redaction_reason = 'verify' WHERE is_internal"
                    )
                    redacted = cur.rowcount
                    conn.rollback()
                    check(
                        "support_supportmessage: a redaction (body + stamp, once) is allowed (bypass)", redacted == 1
                    )
                    for table, why in (
                        ("content_contentversion", "platform content, written only through the console"),
                        ("guidance_weeklycontent", "platform content, the same for every hospital"),
                        ("support_announcement", "platform content, filtered per caller in the app"),
                        ("support_announcementdismissal", "one person's own choice"),
                    ):
                        cur.execute("SELECT relrowsecurity FROM pg_class WHERE relname = %s", [table])
                        check(f"{table} has no RLS by design ({why})", cur.fetchone()[0] is False)

                # Phase 21: the NGO's community register is its own; a referral
                # is exactly its NGO's and its receiving hospital's; the link to
                # the patient it became is the hospital's alone; observations are
                # immutable in the database.
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:

                    def seen21(table: str, *, org=None, ngo=None, where: str = "") -> int:
                        cur.execute("BEGIN")
                        if org is not None:
                            cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org)])
                        if ngo is not None:
                            cur.execute("SELECT set_config('app.current_ngo_id', %s, true)", [str(ngo)])
                        cur.execute("SELECT count(*) FROM " + table + " " + where)
                        n = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        return n

                    for table in (
                        "community_communitymember",
                        "community_communityconsent",
                        "community_communityconsentevent",
                        "community_visitchecklist",
                        "community_homevisit",
                        "community_screeningresult",
                        "outreach_survey",
                        "outreach_surveyresponse",
                    ):
                        check(
                            f"{table}: unscoped 0, NGO A only its own 1 (not NGO B's), hospital A 0",
                            (
                                seen21(table),
                                seen21(table, ngo=ngo_a),
                                seen21(table, ngo=ngo_a, where=f"WHERE ngo_id = '{ngo_b}'"),
                                seen21(table, org=ours),
                            )
                            == (0, 1, 0, 0),
                        )
                    referral_table = "community_communityreferral"
                    check(
                        f"{referral_table}: exactly its two tenants (NGO A 1, hospital A 1, NGO B only its own, "
                        "hospital B only its own, unscoped 0)",
                        (
                            seen21(referral_table, ngo=ngo_a),
                            seen21(referral_table, org=ours),
                            seen21(referral_table, ngo=ngo_b, where=f"WHERE ngo_id = '{ngo_a}'"),
                            seen21(referral_table, org=theirs, where=f"WHERE to_organization_id = '{ours}'"),
                            seen21(referral_table),
                        )
                        == (1, 1, 0, 0, 0),
                    )
                    check(
                        "community_communityreferralevent: follows its referral (NGO A 1, hospital A 1, unscoped 0)",
                        (
                            seen21("community_communityreferralevent", ngo=ngo_a),
                            seen21("community_communityreferralevent", org=ours),
                            seen21("community_communityreferralevent"),
                        )
                        == (1, 1, 0),
                    )
                    link_table = "community_communityreferrallink"
                    check(
                        f"{link_table}: hospital-only (hospital A 1; its own NGO A 0; hospital B 0; unscoped 0)",
                        (
                            seen21(link_table, org=ours),
                            seen21(link_table, ngo=ngo_a),
                            seen21(link_table, org=theirs),
                            seen21(link_table),
                        )
                        == (1, 0, 0, 0),
                    )
                    for statement in (
                        "UPDATE community_homevisit SET notes = 'rewritten'",
                        "DELETE FROM community_homevisit",
                        "UPDATE community_screeningresult SET level = 'high'",
                        "UPDATE community_communityconsentevent SET status = 'withdrawn'",
                        "UPDATE community_communityreferralevent SET reason_category = 'x'",
                        "DELETE FROM community_communityreferrallink",
                        "UPDATE outreach_surveyresponse SET answers = '{}'::jsonb",
                    ):
                        refused = False
                        try:
                            cur.execute("BEGIN")
                            cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                            cur.execute(statement)
                        except psycopg.errors.InsufficientPrivilege:
                            refused = True
                        conn.rollback()
                        check(f"refused even through the bypass: {statement}", refused)
                    cur.execute("BEGIN")
                    cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                    cur.execute(
                        "UPDATE community_homevisit SET notes = '', checkin_latitude = NULL, "
                        "checkin_longitude = NULL, deidentified_at = now()"
                    )
                    cleared = cur.rowcount
                    conn.rollback()
                    check(
                        "community_homevisit: de-identification (notes and check-in cleared, once) is allowed",
                        cleared == 2,
                    )

                # Phase 22: supplies, the rota and training are each NGO's own; an
                # ambulance's fixes are read only while her location is shared
                # (the owner's live grant; the case's hospital while the vehicle
                # is committed); the ledger and the fixes are append-only.
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:

                    def seen22(table: str, *, org=None, ngo=None, where: str = "") -> int:
                        cur.execute("BEGIN")
                        if org is not None:
                            cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org)])
                        if ngo is not None:
                            cur.execute("SELECT set_config('app.current_ngo_id', %s, true)", [str(ngo)])
                        cur.execute("SELECT count(*) FROM " + table + " " + where)
                        n = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        return n

                    for table in (
                        "supplies_supplyitem",
                        "supplies_stockmovement",
                        "emergencies_crewshift",
                        "emergencies_trainingrecord",
                    ):
                        check(
                            f"{table}: unscoped 0, NGO A only its own 1 (not NGO B's), hospital A 0",
                            (
                                seen22(table),
                                seen22(table, ngo=ngo_a),
                                seen22(table, ngo=ngo_a, where=f"WHERE ngo_id = '{ngo_b}'"),
                                seen22(table, org=ours),
                            )
                            == (0, 1, 0, 0),
                        )
                    position_table = "emergencies_ambulanceposition"
                    check(
                        f"{position_table}: NGO A only the fix of its live case (not the closed one), NGO B 0, "
                        "hospital A only the dispatched case's, hospital B 0, unscoped 0",
                        (
                            seen22(position_table, ngo=ngo_a),
                            seen22(position_table, ngo=ngo_b),
                            seen22(position_table, org=ours),
                            seen22(position_table, org=theirs),
                            seen22(position_table),
                        )
                        == (1, 0, 1, 0, 0),
                    )
                    for statement in (
                        "UPDATE supplies_stockmovement SET change = 999",
                        "DELETE FROM supplies_stockmovement",
                        "UPDATE emergencies_ambulanceposition SET latitude = 0",
                    ):
                        refused = False
                        try:
                            cur.execute("BEGIN")
                            cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                            cur.execute(statement)
                        except psycopg.errors.InsufficientPrivilege:
                            refused = True
                        conn.rollback()
                        check(f"refused even through the bypass: {statement}", refused)
                    refused = False
                    try:
                        cur.execute("BEGIN")
                        cur.execute("SELECT set_config('app.current_ngo_id', %s, true)", [str(ngo_a)])
                        cur.execute("DELETE FROM emergencies_ambulanceposition")
                    except psycopg.errors.InsufficientPrivilege:
                        refused = True
                    conn.rollback()
                    check("emergencies_ambulanceposition: an NGO session cannot delete its own fix", refused)
                    cur.execute("BEGIN")
                    cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                    cur.execute("DELETE FROM emergencies_ambulanceposition")
                    pruned = cur.rowcount
                    conn.rollback()
                    check("emergencies_ambulanceposition: the retention sweep (bypass) may delete fixes", pruned == 2)

                # Phase 23: a hospital's subscription, invoices and imports are its
                # own (an NGO session reads none); the admin IP rules are
                # platform-only; the plan catalogue and retention overrides are
                # platform numbers with no RLS.
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:

                    def seen23(table: str, *, org=None, ngo=None, bypass=False, where: str = "") -> int:
                        cur.execute("BEGIN")
                        if org is not None:
                            cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org)])
                        if ngo is not None:
                            cur.execute("SELECT set_config('app.current_ngo_id', %s, true)", [str(ngo)])
                        if bypass:
                            cur.execute("SELECT set_config('app.rls_bypass', 'on', true)")
                        cur.execute("SELECT count(*) FROM " + table + " " + where)
                        n = cur.fetchone()[0]
                        cur.execute("COMMIT")
                        return n

                    for table in ("billing_subscription", "billing_invoice", "bulk_import_importjob"):
                        check(
                            f"{table}: unscoped 0, hospital A only its own 1 (not B's), NGO A 0, bypass 2",
                            (
                                seen23(table),
                                seen23(table, org=ours),
                                seen23(table, org=ours, where=f"WHERE organization_id = '{theirs}'"),
                                seen23(table, ngo=ngo_a),
                                seen23(table, bypass=True),
                            )
                            == (0, 1, 0, 0, 2),
                        )
                    for table in ("platform_admin_platformadminiprule", "billing_plusgrant"):
                        check(
                            f"{table}: platform-only (unscoped 0, hospital A 0, NGO A 0, bypass 1)",
                            (
                                seen23(table),
                                seen23(table, org=ours),
                                seen23(table, ngo=ngo_a),
                                seen23(table, bypass=True),
                            )
                            == (0, 0, 0, 1),
                        )
                    for table, why in (
                        ("billing_plan", "the platform's plan catalogue"),
                        ("platform_admin_retentionsetting", "platform retention numbers"),
                    ):
                        cur.execute("SELECT relrowsecurity FROM pg_class WHERE relname = %s", [table])
                        check(f"{table} has no RLS by design ({why})", cur.fetchone()[0] is False)

                # Phase 1: reference data and the audit-log write path.
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:
                    cur.execute("SELECT count(*) FROM geo_country")
                    countries = cur.fetchone()[0]
                    cur.execute("SELECT count(*) FROM geo_adminarea WHERE country_id = 'PK'")
                    areas = cur.fetchone()[0]
                    check("geo reference tables are readable with no tenant context", countries > 200 and areas > 0)
                    cur.execute("SELECT count(*) FROM monitoring_devicemodel")
                    check("the band-model catalogue is readable with no tenant context", cur.fetchone()[0] >= 1)

                audit_insert = (
                    "INSERT INTO organization_auditlog (id, user_id, action, resource, resource_id, endpoint, timestamp) "
                    "VALUES (gen_random_uuid(), %s, 'READ', 'patients', '', '/api/patients/', now())"
                )
                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:
                    cur.execute("BEGIN")
                    cur.execute("SELECT set_config('app.current_org_id', %s, true)", [str(ours)])
                    cur.execute(audit_insert, [str(our_user_id)])
                    conn.rollback()
                    check("an audit row for our own user is accepted inside our tenant context", True)

                with probe_conn(SCRATCH_DB) as conn, conn.cursor() as cur:
                    refused = False
                    try:
                        cur.execute("BEGIN")
                        cur.execute(audit_insert, [str(our_user_id)])
                    except psycopg.errors.InsufficientPrivilege:
                        refused = True
                    conn.rollback()
                    check(
                        "the same audit row with no tenant context is refused (why the middleware sets one)", refused
                    )

        finally:
            connections["default"].settings_dict["NAME"] = src_db
            connections["default"].close()
            # The database must go first: the role's grants live inside it,
            # and Postgres refuses to drop a role anything still depends on.
            with admin.cursor() as cur:
                cur.execute(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)')
                cur.execute(f'DROP ROLE IF EXISTS "{ROLE}"')

    print()
    if failures:
        print(f"{len(failures)} check(s) failed:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("All checks passed. RLS policies are fail-closed and correctly scoped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
