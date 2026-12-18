"""Seed one complete test hospital so the Postman collections can be run end to end.

Used by ``scripts/api_check/run.py`` (newman). Prints a JSON object of the
collection variables (ids) and the login emails, which the runner feeds to
newman as ``--env-var`` values.

Refuses to run with DEBUG off: it creates accounts with a known password and
must never touch a real deployment's data. Idempotent: re-running reuses the
hospital (looked up by its admin's email) and adds nothing twice.
"""

import importlib
import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test import override_settings
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.organization.models import Organization
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.staff.models import Staff
from momcare_platform.core.users.models import Role, User

PASSWORD = "ApiCheck!2026"
DOMAIN = "apicheck.test"

# A reading the trained model scores High (from the model's own tests), so the
# seed also produces a risk assessment and a live alert to exercise.
HIGH_READING = {
    "age": 35,
    "systolic_bp": 185,
    "diastolic_bp": 125,
    "body_temp_f": 103.0,
    "heart_rate": 130,
    "hemoglobin": 6.0,
    "blood_glucose": 250,
    "stress_score": 9,
    "phys_activity_score": 1,
}


def _user(email, role_code, org=None, first="Test", last="User"):
    user = User.objects.filter(email=email).first()
    if user is None:
        user = User.objects.create_user(
            email=email,
            password=PASSWORD,
            first_name=first,
            last_name=last,
            role=Role.objects.get(code=role_code),
        )
    user.organization = org
    user.is_email_verified = True
    user.save()
    return user


class Command(BaseCommand):
    help = "Seed a complete test hospital for the Postman/newman API check (DEBUG only)."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_api_check refuses to run with DEBUG off.")
        # Phase 7: the seed's High reading emails her family and care team. The
        # in-memory backend keeps those messages out of this command's stdout,
        # which the runner parses as JSON (the console backend would print them).
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"), bypass_rls():
            out = self._seed()
        self.stdout.write(json.dumps(out, indent=2))

    def _seed(self):
        admin = _user(f"admin@{DOMAIN}", settings.ROLE_HOSPITAL_ADMIN, first="Amina", last="Siddiqui")
        org = Organization.objects.filter(owner=admin).first()
        if org is None:
            fields = {f.name for f in Organization._meta.get_fields()}
            extra = {"country_code": "PK"} if "country_code" in fields else {}
            org = Organization.objects.create(
                name="API Check Hospital",
                owner=admin,
                status=Organization.STATUS_APPROVED,
                email=f"info@{DOMAIN}",
                phone="0512345678",
                city="Islamabad",
                country="Pakistan",
                **extra,
            )
        admin.organization = org
        admin.save()

        staff = {}
        for role, first in (
            (settings.ROLE_PROVIDER, "Sara"),
            (settings.ROLE_NURSE, "Fatima"),
            (settings.ROLE_CARE_MANAGER, "Hina"),
        ):
            user = _user(f"{role}@{DOMAIN}", role, org, first=first, last="Khan")
            staff[role] = Staff.objects.get_or_create(user=user, defaults={"employee_id": f"API-{role[:4].upper()}"})[
                0
            ]

        platform = _user(f"platform@{DOMAIN}", settings.ROLE_PLATFORM_ADMIN, None, first="Platform", last="Admin")

        patient_user = _user(f"mother@{DOMAIN}", settings.ROLE_PATIENT, org, first="Ayesha", last="Bibi")
        Patient = apps.get_model("patients", "Patient")
        patient = Patient.objects.filter(user=patient_user).first()
        if patient is None:
            patient = onboard_patient(
                organization=org,
                patient_data={
                    "first_name": "Ayesha",
                    "last_name": "Bibi",
                    "date_of_birth": timezone.now().date() - timedelta(days=365 * 28),
                },
                pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=24)},
            )
            patient.user = patient_user
            patient.save()
        pregnancy = patient.current_pregnancy
        for field, role in (("provider", "provider"), ("nurse", "nurse"), ("care_manager", "care_manager")):
            if hasattr(pregnancy, field) and getattr(pregnancy, field + "_id", None) is None:
                setattr(pregnancy, field, staff[role])
        pregnancy.save()

        # Phase 7: one emergency contact with an email and her family_alerts
        # consent, BEFORE the High reading below, so it emails her family and
        # the public "I am with her" link has a real token to use.
        from momcare_platform.core.patients import emergency_contacts  # noqa: PLC0415
        from momcare_platform.core.patients.consents import has_consent, record_consent  # noqa: PLC0415

        if not emergency_contacts.contacts_for(patient):
            emergency_contacts.create_contact(
                patient,
                {"name": "Bilal Ahmed", "relation": "Husband", "phone": "03007654321", "email": f"bilal@{DOMAIN}"},
            )
        if not has_consent(patient, "family_alerts"):
            record_consent(
                purpose="family_alerts",
                status="granted",
                recorded_by=admin,
                recorded_via="staff",
                patient=patient,
                note="API check seed",
            )

        VitalReading = apps.get_model("monitoring", "VitalReading")
        if not VitalReading.objects.filter(pregnancy=pregnancy).exists():
            VitalReading.objects.create(
                pregnancy=pregnancy,
                source=VitalReading.SOURCE_MANUAL,
                recorded_at=timezone.now() - timedelta(minutes=5),
                **HIGH_READING,
            )
        RiskAssessment = apps.get_model("monitoring", "RiskAssessment")
        Alert = apps.get_model("alerts", "Alert")
        assessment = RiskAssessment.objects.filter(pregnancy=pregnancy).order_by("-assessed_at").first()
        alert = Alert.objects.filter(pregnancy=pregnancy).order_by("-pk").first()
        location = patient.location
        # Phase 5: a band handed to her a day ago and not yet paired, so the
        # mobile My Device folder can pair it and upload a window.
        Device = apps.get_model("monitoring", "Device")
        band = Device.objects.filter(serial_number="API-BAND-0001").first()
        if band is None:
            band = Device.objects.create(organization=org, serial_number="API-BAND-0001", notes="API check band")
        if not Device.objects.filter(assigned_pregnancy=pregnancy, status="assigned").exists():
            band.assigned_pregnancy = pregnancy
            band.status = "assigned"
            band.assigned_at = timezone.now() - timedelta(days=1)
            band.save()
        # Phase 6: she agreed to document storage, so the document and lab-report
        # uploads in both collections can store their file.

        if not has_consent(patient, "document_storage"):
            record_consent(
                purpose="document_storage",
                status="granted",
                recorded_by=admin,
                recorded_via="staff",
                patient=patient,
                note="API check seed",
            )
        # Phase 14: and to AI meal recognition (her own choice, in the app), so
        # a meal photo is analysed even when a real vision engine is configured.
        if not has_consent(patient, "ai_meal_recognition"):
            record_consent(
                purpose="ai_meal_recognition",
                status="granted",
                recorded_by=patient.user,
                recorded_via="patient_app",
                user=patient.user,
                note="API check seed",
            )
        ClinicalTag = apps.get_model("clinical_notes", "ClinicalTag")
        tag = ClinicalTag.objects.filter(organization=org, name="API Check").first()
        if tag is None:
            tag = ClinicalTag.objects.create(organization=org, name="API Check", color="#00a86b")

        # Phase 7: a usable "I am with her" link from the family email.
        from momcare_platform.core.notifications.models import EmailOutbox  # noqa: PLC0415
        from momcare_platform.core.notifications.outbox import presence_token  # noqa: PLC0415

        family_email = (
            EmailOutbox.objects.filter(audience="family", target_id=alert.id, status__in=("queued", "sent"))
            .order_by("-created_at")
            .first()
            if alert
            else None
        )

        phase8 = self._seed_phase8(org, location, staff, patient, pregnancy, admin)
        phase9 = self._seed_phase9(org)
        phase10a = self._seed_phase10a(org, patient, admin)
        phase10b = self._seed_phase10b(org)
        phase11 = self._seed_phase11(org, admin)
        phase13 = self._seed_phase13(org)
        phase14 = self._seed_phase14(pregnancy, patient_user)
        phase15 = self._seed_phase15(org)
        phase16 = self._seed_phase16(pregnancy, staff[settings.ROLE_PROVIDER].user)
        phase17 = self._seed_phase17(org, location, staff, patient)
        phase18 = self._seed_phase18(org, location, staff)
        phase19 = self._seed_phase19(org, location, staff, patient, pregnancy)
        phase20 = self._seed_phase20(org, staff, platform)
        phase21 = self._seed_phase21(org)
        phase22 = self._seed_phase22(org)
        phase23 = self._seed_phase23(org, platform, admin)

        return {
            "password": PASSWORD,
            "logins": {
                "hospital_admin": admin.email,
                "provider": staff["provider"].user.email,
                "nurse": staff["nurse"].user.email,
                "care_manager": staff["care_manager"].user.email,
                "platform_admin": platform.email,
                "patient": patient_user.email,
                "ngo_admin": phase10a.pop("_ngo_admin_email"),
                "ngo_coordinator": phase10a.pop("_ngo_coordinator_email"),
                "receiving_admin": phase11.pop("_receiving_admin_email"),
                "postnatal_mother": phase18.pop("_postnatal_mother_email"),
                "family_member": phase19.pop("_family_member_email"),
                "field_worker": phase21.pop("_field_worker_email"),
            },
            "vars": {
                "organization_id": str(org.id),
                "location_id": str(location.id),
                "target_location_id": str(location.id),
                "location_manager_id": str(staff["care_manager"].user_id),
                "staff_id": str(staff["nurse"].id),
                "provider_staff_id": str(staff["provider"].id),
                "nurse_staff_id": str(staff["nurse"].id),
                "care_manager_staff_id": str(staff["care_manager"].id),
                "patient_id": str(patient.id),
                "pregnancy_id": str(pregnancy.id),
                "assessment_id": str(assessment.id) if assessment else "",
                "alert_id": str(alert.id) if alert else "",
                "tag_id": str(tag.id),
                "band_serial": band.serial_number,
                "presence_token": presence_token(family_email) if family_email else "",
                **phase8,
                **phase9,
                **phase10a,
                **phase10b,
                **phase11,
                **phase13,
                **phase14,
                **phase15,
                **phase16,
                **phase17,
                **phase18,
                **phase19,
                **phase20,
                **phase21,
                **phase22,
                **phase23,
            },
        }

    def _seed_phase8(self, org, location, staff, patient, pregnancy, admin) -> dict:
        """Phase 8: a scheduled medicine, a symptom report, an instruction, and
        appointment slots -- three bookable ones (staff booking, her booking and
        her reschedule) plus a booked appointment that has already started, so
        Mark No-Show has something to mark. Reached through ``importlib`` /
        ``apps.get_model``: core never imports modules statically."""
        import importlib  # noqa: PLC0415

        provider_user = staff["provider"].user
        care_plans = importlib.import_module("momcare_platform.modules.pregnancy.care_plans.services")
        adherence = importlib.import_module("momcare_platform.modules.pregnancy.adherence.services")
        symptoms = importlib.import_module("momcare_platform.modules.pregnancy.symptoms.services")
        guidance = importlib.import_module("momcare_platform.modules.pregnancy.guidance.services")

        plan = care_plans.ensure_care_plan(pregnancy)
        Medication = apps.get_model("care_plans", "CarePlanMedication")
        medication = Medication.objects.filter(care_plan=plan, text__startswith="Iron 60 mg").first()
        if medication is None:
            medication = Medication.objects.create(
                care_plan=plan, text="Iron 60 mg + folic acid 400 mcg, once daily after food", added_by=provider_user
            )
        today = timezone.localdate()
        adherence.save_schedule(
            medication, times=["08:00", "20:00"], start_date=today, end_date=None, by=provider_user
        )

        SymptomReport = apps.get_model("symptoms", "SymptomReport")
        report = SymptomReport.objects.filter(pregnancy=pregnancy).first() or symptoms.create_report(
            pregnancy, signs=["swelling_face_hands_legs"], note="Ankles swollen since yesterday", by=patient.user
        )
        Instruction = apps.get_model("guidance", "PatientInstruction")
        if not Instruction.objects.filter(pregnancy=pregnancy).exists():
            guidance.create_instruction(
                pregnancy,
                category="care_advice",
                text="Rest on your left side for an hour after lunch and keep your feet raised.",
                by=provider_user,
            )

        Slot = apps.get_model("appointments", "AvailabilitySlot")
        Appointment = apps.get_model("appointments", "Appointment")
        base = (timezone.now() + timedelta(days=3)).replace(minute=0, second=0, microsecond=0)

        def slot(start, minutes=30, appointment_type=""):
            found = Slot.objects.filter(staff=staff["provider"], starts_at=start).first()
            return found or Slot.objects.create(
                organization=org,
                location=location,
                staff=staff["provider"],
                starts_at=start,
                ends_at=start + timedelta(minutes=minutes),
                appointment_type=appointment_type,
                created_by=admin,
            )

        bookable = slot(base)
        reschedule_to = slot(base + timedelta(hours=1))
        staff_reschedule_to = slot(base + timedelta(hours=2))
        past = slot(timezone.now().replace(second=0, microsecond=0) - timedelta(hours=1), appointment_type="anc_visit")
        past_appointment = Appointment.objects.filter(slot=past).first() or Appointment.objects.create(
            organization=org,
            patient=patient,
            pregnancy=pregnancy,
            slot=past,
            location=location,
            staff=staff["provider"],
            appointment_type="anc_visit",
            starts_at=past.starts_at,
            ends_at=past.ends_at,
            booked_by=admin,
        )
        return {
            "medication_care_plan_id": str(plan.id),
            "scheduled_medication_id": str(medication.id),
            "symptom_report_id": str(report.id),
            "bookable_slot_id": str(bookable.id),
            "reschedule_slot_id": str(reschedule_to.id),
            "staff_reschedule_slot_id": str(staff_reschedule_to.id),
            "past_appointment_id": str(past_appointment.id),
            # Create Slot needs a future time that does not overlap the seeded ones.
            "new_slot_starts_at": (base + timedelta(days=2)).isoformat(),
            "new_slot_ends_at": (base + timedelta(days=2, minutes=30)).isoformat(),
        }

    def _seed_phase9(self, org) -> dict:
        """Phase 9 (platform console): two pending applications (one to approve,
        then suspend and reactivate; one to reject), two approved hospitals each
        with a pending deactivation request (one to approve, one to dismiss),
        and a staff account for the user-governance requests -- never one of
        the logins the run itself signs in with."""
        import io  # noqa: PLC0415

        from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: PLC0415
        from PIL import Image  # noqa: PLC0415

        from momcare_platform.core.organization.models import OrganizationDeactivationRequest  # noqa: PLC0415
        from momcare_platform.core.organization.services import store_license_document  # noqa: PLC0415

        def hospital(slug: str, name: str, status: str):
            owner = _user(f"{slug}@{DOMAIN}", settings.ROLE_HOSPITAL_ADMIN, first="Owner", last=name.split()[-2])
            found = Organization.objects.filter(owner=owner).first()
            if found is None:
                found = Organization.objects.create(
                    name=name,
                    owner=owner,
                    status=status,
                    email=f"info-{slug}@{DOMAIN}",
                    phone="0519876543",
                    city="Lahore",
                    state="Punjab",
                    country="Pakistan",
                    country_code="PK",
                    license_number=f"PHC-{slug.upper()}-2026",
                )
            owner.organization = found
            owner.save()
            return found

        pending = hospital("pending", "API Check Pending Hospital", Organization.STATUS_PENDING)
        if pending.license_document is None:
            buffer = io.BytesIO()
            Image.new("RGB", (160, 100), "white").save(buffer, format="PNG")
            store_license_document(
                pending,
                SimpleUploadedFile("licence.png", buffer.getvalue(), content_type="image/png"),
                by=pending.owner,
            )
        reject = hospital("reject", "API Check Unverified Hospital", Organization.STATUS_PENDING)
        closing = hospital("closing", "API Check Closing Hospital", Organization.STATUS_APPROVED)
        staying = hospital("staying", "API Check Staying Hospital", Organization.STATUS_APPROVED)
        requests = {}
        for key, target in (("deactivation_request_id", closing), ("dismiss_deactivation_request_id", staying)):
            row = target.deactivation_requests.order_by("-created_at").first()
            if row is None:
                row = OrganizationDeactivationRequest.objects.create(
                    organization=target,
                    requested_by=target.owner,
                    reason="We are merging with another hospital group.",
                )
            requests[key] = str(row.id)
        governed = _user(f"governance@{DOMAIN}", settings.ROLE_NURSE, org, first="Rabia", last="Malik")
        Staff.objects.get_or_create(user=governed, defaults={"employee_id": "API-GOV"})
        return {
            "pending_hospital_id": str(pending.id),
            "reject_hospital_id": str(reject.id),
            "governed_user_id": str(governed.id),
            **requests,
        }

    def _seed_phase10a(self, org, patient, admin) -> dict:
        """Phase 10A (NGO portal): a verified NGO covering Punjab with an
        ngo_admin and an ngo_coordinator login, four bands in stock and one
        lent to the API Check Hospital and silent for a day (so a field task
        exists), a pending band application from a woman not yet enrolled
        anywhere, and two NGO applications for the console: one pending (to
        review and approve) and one already under review (to reject)."""
        import io  # noqa: PLC0415
        from datetime import date  # noqa: PLC0415

        from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: PLC0415
        from PIL import Image  # noqa: PLC0415

        from momcare_platform.core.geo.models import AdminArea  # noqa: PLC0415
        from momcare_platform.core.ngo import services as ngo_services  # noqa: PLC0415
        from momcare_platform.core.ngo.models import Ngo, NgoServiceArea  # noqa: PLC0415

        band_services = __import__("momcare_platform.modules.pregnancy.bands.services", fromlist=["services"])
        Device = apps.get_model("monitoring", "Device")
        BandApplication = apps.get_model("bands", "BandApplication")
        NgoTask = apps.get_model("bands", "NgoTask")

        punjab = AdminArea.objects.get(code="PK-PB")
        sindh = AdminArea.objects.get(code="PK-SD")

        def png(name: str):
            buffer = io.BytesIO()
            Image.new("RGB", (160, 100), "white").save(buffer, format="PNG")
            return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")

        def application(slug: str, name: str, status: str, with_optional: bool = False) -> Ngo:
            found = Ngo.objects.filter(rep_email=f"rep-{slug}@{DOMAIN}").first()
            if found is not None:
                return found
            documents = {
                "registration_certificate": png("registration.png"),
                "authorization_letter": png("authorisation.png"),
            }
            if with_optional:
                documents["ntn_document"] = png("ntn.png")
            ngo = ngo_services.submit_application(
                {
                    "name": name,
                    "email": f"info-{slug}@{DOMAIN}",
                    "phone": "0421234567",
                    "website": "",
                    "country_code": "PK",
                    "country": "Pakistan",
                    "admin1": punjab,
                    "admin2": None,
                    "address": "12 Mall Road, Lahore",
                    "registration_authority": "Registrar of Societies",
                    "registration_type": "Registered Society",
                    "registration_number": f"RS-{slug.upper()}-2015",
                    "registration_date": date(2015, 3, 1),
                    "registration_expiry_date": None,
                    "ntn": "",
                    "rep_name": "Zara Ahmed",
                    "rep_national_id": "35202-1234567-1",
                    "rep_designation": "Director",
                    "rep_email": f"rep-{slug}@{DOMAIN}",
                    "rep_phone": "03001234567",
                    "declaration_accepted_at": timezone.now(),
                },
                documents,
                [{"country_code": "PK", "admin1": punjab, "admin2": None}],
            )
            if status != ngo.status:
                Ngo.objects.filter(pk=ngo.pk).update(status=status)
                ngo.refresh_from_db()
            return ngo

        review = application("review", "API Check Applicant NGO", Ngo.STATUS_PENDING, with_optional=True)
        reject = application("rejectngo", "API Check Unverified NGO", Ngo.STATUS_UNDER_REVIEW)
        documents = {d.doc_type: str(d.pk) for d in review.documents.all()}

        # The verified NGO the portal folders run against.
        ngo = application("bands", "API Check Bands NGO", Ngo.STATUS_VERIFIED)
        ngo_admin = _user(f"ngo-admin@{DOMAIN}", settings.ROLE_NGO_ADMIN, None, first="Zara", last="Ahmed")
        coordinator = _user(
            f"ngo-coordinator@{DOMAIN}", settings.ROLE_NGO_COORDINATOR, None, first="Sana", last="Iqbal"
        )
        for member in (ngo_admin, coordinator):
            member.ngo = ngo
            member.save(update_fields=["ngo", "updated_at"])
        if ngo.admin_user_id is None:
            Ngo.objects.filter(pk=ngo.pk).update(admin_user=ngo_admin, verified_at=timezone.now())
        NgoServiceArea.objects.get_or_create(
            ngo=ngo, admin1=punjab, admin2=None, is_active=True, defaults={"country_code": "PK"}
        )

        if not Device.objects.filter(owner_ngo=ngo).exists():
            band_services.add_bands(ngo, batch="2026-A", by=ngo_admin, quantity=5)
        stock = list(Device.objects.filter(owner_ngo=ngo).order_by("serial_number"))
        # The fifth band is lent to the API Check Hospital and silent for a
        # day, so "generate tasks" has a band_offline task for the Tasks folder.
        lent = stock[-1]
        if lent.ngo_status == Device.NGO_IN_STOCK:
            band_services.lend_to_hospital(lent, organization_id=org.pk, by=ngo_admin, subsidy_level="partial")
            Device.objects.filter(pk=lent.pk).update(last_seen_at=timezone.now() - timedelta(days=1), battery_pct=40)
            band_services.generate_tasks()
        task = NgoTask.objects.filter(ngo=ngo).order_by("created_at").first()

        applicant = _user(f"band-applicant@{DOMAIN}", settings.ROLE_PATIENT, None, first="Mariam", last="Bibi")
        band_application = BandApplication.objects.filter(applicant_user=applicant, ngo=ngo).first()
        if band_application is None:
            band_application = band_services.submit_mother_application(
                applicant,
                ngo=ngo,
                admin1=punjab,
                admin2=None,
                country_code="PK",
                note="I live 30 km from the nearest clinic.",
                consent=True,
            )
        # A second pending application (Reject Band Application) and a patient
        # with no app account for the hospital's own application.
        second = _user(f"band-applicant-2@{DOMAIN}", settings.ROLE_PATIENT, None, first="Rabia", last="Khan")
        reject_application = BandApplication.objects.filter(applicant_user=second, ngo=ngo).first()
        if reject_application is None:
            reject_application = band_services.submit_mother_application(
                second, ngo=ngo, admin1=punjab, admin2=None, country_code="PK", note="", consent=True
            )
        Patient = apps.get_model("patients", "Patient")
        band_patient = Patient.objects.filter(organization=org, first_name="Hina", last_name="Bibi").first()
        if band_patient is None:
            band_patient = onboard_patient(
                organization=org,
                patient_data={
                    "first_name": "Hina",
                    "last_name": "Bibi",
                    "date_of_birth": timezone.now().date() - timedelta(days=365 * 24),
                },
                pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=20)},
            )
        if band_patient.admin1_id is None:
            band_patient.admin1 = punjab
            band_patient.save(update_fields=["admin1", "updated_at"])
        return {
            "band_reject_application_id": str(reject_application.pk),
            "band_patient_id": str(band_patient.pk),
            "_ngo_admin_email": ngo_admin.email,
            "_ngo_coordinator_email": coordinator.email,
            "band_ngo_id": str(ngo.pk),
            "ngo_review_id": str(review.pk),
            "ngo_reject_id": str(reject.pk),
            "ngo_document_id": documents.get("registration_certificate", ""),
            "ngo_document_2_id": documents.get("authorization_letter", ""),
            "ngo_optional_document_id": documents.get("ntn_document", ""),
            "ngo_band_id": str(stock[0].pk),
            "ngo_retire_band_id": str(stock[1].pk),
            "band_application_id": str(band_application.pk),
            "ngo_task_id": str(task.pk) if task else "",
            "ngo_coordinator_id": str(coordinator.pk),
            "punjab_admin1_id": str(punjab.pk),
            "sindh_admin1_id": str(sindh.pk),
        }

    def _seed_phase10b(self, org) -> dict:
        """Phase 10B (emergencies, fleet, camps, programmes): an ambulance of
        the seed NGO (Punjab), four SOS cases from women enrolled nowhere --
        one waiting (the NGO folder accepts it and runs it to close), one to
        decline, one already accepted (to cancel), one already handed over at
        the API Check Hospital (the hospital folder closes it) -- a camp that
        has started (to complete), an upcoming camp near the mobile folder's
        location, a programme to close, and the open hospital loan for the
        band-loan coordination note. Core may not import modules, so they are
        reached through importlib, as elsewhere."""
        import importlib  # noqa: PLC0415

        from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

        emergency_services = importlib.import_module("momcare_platform.modules.pregnancy.emergencies.services")
        Ambulance = apps.get_model("emergencies", "Ambulance")
        EmergencyCase = apps.get_model("emergencies", "EmergencyCase")
        HealthCamp = apps.get_model("outreach", "HealthCamp")
        Programme = apps.get_model("outreach", "Programme")
        BandLoan = apps.get_model("bands", "BandLoan")
        AdminArea = apps.get_model("geo", "AdminArea")

        ngo = Ngo.objects.get(name="API Check Bands NGO")
        ngo_admin = ngo.admin_user
        punjab = AdminArea.objects.get(code="PK-PB")
        ambulance, _ = Ambulance.objects.get_or_create(
            ngo=ngo,
            registration_number="API-AMB-01",
            is_active=True,
            defaults={"vehicle_type": "bls", "capacity": 2, "base_admin1": punjab, "base_address": "Rescue station"},
        )

        def case_for(slug: str, first: str):
            mother = _user(f"sos-{slug}@{DOMAIN}", settings.ROLE_PATIENT, None, first=first, last="Bibi")
            existing = EmergencyCase.objects.filter(patient_user=mother).order_by("-requested_at").first()
            if existing is not None:
                return existing
            case, _created = emergency_services.send_sos(
                mother,
                acknowledged=True,
                latitude=Decimal("31.520400"),
                longitude=Decimal("74.358700"),
                accuracy_m=30,
                address="House 12, Street 4, Model Town, Lahore",
                callback_phone="03001234567",
                country_code="PK",
                admin1=punjab,
            )
            return case

        waiting = case_for("waiting", "Nadia")
        declined = case_for("decline", "Saima")
        to_cancel = case_for("cancel", "Kiran")
        if to_cancel.status == EmergencyCase.STATUS_REQUESTED:
            emergency_services.accept(to_cancel, ngo_id=ngo.pk, by=ngo_admin)
        handover = case_for("handover", "Uzma")
        if handover.status == EmergencyCase.STATUS_REQUESTED:
            emergency_services.accept(handover, ngo_id=ngo.pk, by=ngo_admin)
            emergency_services.set_destination(handover, ngo_id=ngo.pk, by=ngo_admin, organization_id=org.pk)
            for action in ("dispatch", "en_route", "arrive", "hand_over"):
                emergency_services.advance(
                    handover, action=action, ngo_id=ngo.pk, by=ngo_admin, ambulance_id=ambulance.pk
                )

        now = timezone.now()
        held, _ = HealthCamp.objects.get_or_create(
            ngo=ngo,
            title="API Check camp (today)",
            defaults={
                "starts_at": now - timedelta(hours=2),
                "ends_at": now + timedelta(hours=4),
                "admin1": punjab,
                "address": "Community hall, Township, Lahore",
                "expected_attendance": 60,
            },
        )
        HealthCamp.objects.get_or_create(
            ngo=ngo,
            title="API Check camp (next week)",
            defaults={
                "starts_at": now + timedelta(days=7),
                "ends_at": now + timedelta(days=7, hours=6),
                "admin1": punjab,
                "address": "Government Girls School, Model Town, Lahore",
                "latitude": Decimal("31.483000"),
                "longitude": Decimal("74.325000"),
                "services": ["Antenatal check-up", "Iron supplements"],
                "expected_attendance": 80,
            },
        )
        closable, _ = Programme.objects.get_or_create(
            ngo=ngo,
            name="API Check pilot programme",
            status="active",
            defaults={"starts_on": now.date() - timedelta(days=90), "funder": "Pilot donor"},
        )
        hospital_loan = (
            BandLoan.objects.filter(
                ngo=ngo, borrower_kind="hospital", borrower_organization=org, returned_at__isnull=True
            )
            .order_by("-loaned_at")
            .first()
        )
        return {
            "emergency_case_id": str(waiting.pk),
            "emergency_decline_case_id": str(declined.pk),
            "emergency_cancel_case_id": str(to_cancel.pk),
            "hospital_handover_case_id": str(handover.pk),
            "ngo_ambulance_id": str(ambulance.pk),
            "destination_hospital_id": str(org.pk),
            "ngo_band_loan_id": str(hospital_loan.pk) if hospital_loan else "",
            "hospital_loaned_band_id": str(hospital_loan.device_id) if hospital_loan else "",
            "held_camp_id": str(held.pk),
            "closable_programme_id": str(closable.pk),
        }

    def _seed_phase11(self, org, admin) -> dict:
        """Phase 11 (patient transfer): a second approved hospital with its own
        administrator (the run's ``receiving_admin`` login) and a maternity
        branch, and three women of the API Check Hospital kept for transfers --
        never the run's main mother, whose record the other folders keep using:
        one the folder itself refers and the receiver accepts
        (``transfer_patient_id``), one already referred for the sender to
        withdraw (``cancel_transfer_id``) and one for the receiver to decline
        (``decline_transfer_id``). Module code reached through importlib, as elsewhere."""
        import importlib  # noqa: PLC0415

        from momcare_platform.core.locations.models import Location  # noqa: PLC0415

        transfers = importlib.import_module("momcare_platform.modules.pregnancy.transfers.services")
        PatientTransfer = apps.get_model("transfers", "PatientTransfer")

        receiving_admin = _user(
            f"referral-admin@{DOMAIN}", settings.ROLE_HOSPITAL_ADMIN, first="Nadia", last="Qureshi"
        )
        receiving = Organization.objects.filter(owner=receiving_admin).first()
        if receiving is None:
            receiving = Organization.objects.create(
                name="API Check Referral Hospital",
                owner=receiving_admin,
                status=Organization.STATUS_APPROVED,
                email=f"referral@{DOMAIN}",
                phone="0512345679",
                city="Rawalpindi",
                country="Pakistan",
                country_code="PK",
            )
        receiving_admin.organization = receiving
        receiving_admin.save()
        wing, _ = Location.objects.get_or_create(
            organization=receiving,
            name="Referral Maternity Wing",
            defaults={"city": "Rawalpindi", "country": "Pakistan", "location_manager": receiving_admin},
        )
        Patient = apps.get_model("patients", "Patient")

        def woman(first: str, national_id: str):
            found = Patient.objects.filter(organization=org, first_name=first, last_name="Transfer").first()
            if found is None:
                found = onboard_patient(
                    organization=org,
                    patient_data={
                        "first_name": first,
                        "last_name": "Transfer",
                        "national_id": national_id,
                        "date_of_birth": timezone.now().date() - timedelta(days=365 * 27),
                    },
                    pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=30)},
                )
            return Patient.objects.select_related("organization", "location").get(pk=found.pk)

        def referred(patient):
            open_one = PatientTransfer.objects.filter(patient=patient, status=PatientTransfer.STATUS_REQUESTED).first()
            return open_one or transfers.request_transfer(
                patient=patient,
                to_organization_id=receiving.pk,
                reason="relocation",
                note="Family moving to Rawalpindi next week.",
                by=admin,
            )

        to_move = woman("Rabia", "3740512345671")
        to_cancel = referred(woman("Sadia", "3740512345672"))
        to_decline = referred(woman("Mehwish", "3740512345673"))
        return {
            "_receiving_admin_email": receiving_admin.email,
            "receiving_hospital_id": str(receiving.pk),
            "receiving_location_id": str(wing.pk),
            "transfer_patient_id": str(to_move.pk),
            "cancel_transfer_id": str(to_cancel.pk),
            "decline_transfer_id": str(to_decline.pk),
        }

    def _seed_phase13(self, org) -> dict:
        """Phase 13 (account closure): four pending requests from women kept for
        it -- never the run's main mother, whose account the mobile folders keep
        using. Two app accounts of the API Check Hospital (one the web folder
        completes, ``account_closure_id``; one it rejects,
        ``reject_account_closure_id``) and two enrolled nowhere, for the console
        (``console_account_closure_id``, ``console_reject_account_closure_id``).
        Module code reached through apps.get_model / importlib, as elsewhere."""
        import importlib  # noqa: PLC0415

        closure = importlib.import_module("momcare_platform.modules.pregnancy.privacy.closure")
        AccountClosureRequest = apps.get_model("privacy", "AccountClosureRequest")

        def asked(email: str, hospital, first: str) -> str:
            account = _user(email, settings.ROLE_PATIENT, org=hospital, first=first, last="Closure")
            pending = AccountClosureRequest.objects.filter(user=account, status="pending").first()
            return str((pending or closure.request_closure(account, reason="I no longer use the app.")).pk)

        return {
            "account_closure_id": asked(f"closure-complete@{DOMAIN}", org, "Fozia"),
            "reject_account_closure_id": asked(f"closure-reject@{DOMAIN}", org, "Kiran"),
            "console_account_closure_id": asked(f"closure-console@{DOMAIN}", None, "Lubna"),
            "console_reject_account_closure_id": asked(f"closure-console-reject@{DOMAIN}", None, "Saima"),
        }

    def _seed_phase14(self, pregnancy, patient_user) -> dict:
        """Phase 14: one meal photo of the main mother still waiting for her
        answer, for Discard Meal Photo (``discard_meal_photo_id``), and one whose
        analysis failed, for Retry Meal Photo Analysis (``retry_meal_photo_id``);
        the folder's own Upload Meal Photo is confirmed. Module code through
        importlib."""
        import importlib  # noqa: PLC0415
        import io  # noqa: PLC0415

        from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: PLC0415
        from PIL import Image  # noqa: PLC0415

        nutrition = importlib.import_module("momcare_platform.modules.pregnancy.nutrition.services")
        shared = importlib.import_module("momcare_platform.modules.pregnancy.shared")
        MealPhoto = apps.get_model("nutrition", "MealPhoto")

        def photo(slot: str):
            found = MealPhoto.objects.filter(pregnancy=pregnancy, status="awaiting_confirmation", meal_slot=slot)
            if found.exists():
                return found.first()
            buffer = io.BytesIO()
            Image.new("RGB", (160, 100), "white").save(buffer, format="PNG")
            return nutrition.store_photo(
                pregnancy,
                SimpleUploadedFile("meal.png", buffer.getvalue(), content_type="image/png"),
                by=patient_user,
                day=shared.local_today(pregnancy),
                meal_slot=slot,
            )

        waiting = photo("snack")
        failed = photo("breakfast")
        # As if the vision model had not answered: the state Retry starts from.
        MealPhoto.objects.filter(pk=failed.pk).update(analysis_status="failed", analysis={"failure": "error"})
        return {"discard_meal_photo_id": str(waiting.pk), "retry_meal_photo_id": str(failed.pk)}

    def _seed_phase15(self, org) -> dict:
        """Phase 15 (band calibration): a catalogue model, and a second band of
        the API Check Hospital on a woman kept for it (never the run's main
        mother, whose band the Devices and My Device folders move around), paired,
        on firmware 2.4.1, with one stored 5-minute window carrying a blood
        pressure. ``calibration_measured_at`` falls inside that window, so the
        web Device Calibration folder's Create matches it. The model also serves
        the console's calibration report and validation requests
        (``calibration_model_id``); the folder's own validation is revoked, so
        nothing is left marked validated. Module code through importlib."""
        import importlib  # noqa: PLC0415

        ingestion = importlib.import_module("momcare_platform.modules.pregnancy.vitals.ingestion")
        vitals_services = importlib.import_module("momcare_platform.modules.pregnancy.vitals.services")
        DeviceModel = apps.get_model("monitoring", "DeviceModel")
        Device = apps.get_model("monitoring", "Device")
        Patient = apps.get_model("patients", "Patient")

        model, _ = DeviceModel.objects.get_or_create(
            manufacturer="API Check Wearables",
            model_name="Pulse Band (simulated)",
            defaults={"vitals_supported": ["heart_rate", "spo2", "temperature", "respiratory_rate", "blood_pressure"]},
        )
        patient = Patient.objects.filter(organization=org, first_name="Rabia", last_name="Calibration").first()
        if patient is None:
            patient = onboard_patient(
                organization=org,
                patient_data={"first_name": "Rabia", "last_name": "Calibration", "date_of_birth": date(1995, 3, 14)},
                pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=28)},
            )
        pregnancy = patient.current_pregnancy
        band = Device.objects.filter(serial_number="API-BAND-CAL-01").first()
        if band is None:
            band = Device.objects.create(organization=org, serial_number="API-BAND-CAL-01", model=model)
        now = timezone.now()
        start = now.replace(second=0, microsecond=0) - timedelta(minutes=30 + now.minute % 5)
        if band.assigned_pregnancy_id != pregnancy.id:
            vitals_services.assign_device(device=band, pregnancy=pregnancy)
            Device.objects.filter(pk=band.pk).update(
                assigned_at=now - timedelta(days=1), paired_at=now - timedelta(days=1), firmware="2.4.1"
            )
            band.refresh_from_db()
        existing = band.readings.filter(window_start__isnull=False).order_by("-window_start").first()
        if existing is None:
            window = {
                "window_start": start.isoformat(),
                "samples": {"heart_rate": [82] * 300, "spo2": [98] * 300, "temperature": [36.8] * 300},
                "bp": [{"systolic": 128, "diastolic": 84, "measured_at": (start + timedelta(seconds=60)).isoformat()}],
            }
            ingestion.ingest_windows(band, ingestion.parse_batch({"windows": [window]}))
        elif existing.window_start is not None:
            start = existing.window_start
        return {
            "calibration_device_id": str(band.pk),
            "calibration_model_id": str(model.pk),
            "calibration_measured_at": (start + timedelta(seconds=90)).isoformat(),
        }

    def _seed_phase16(self, pregnancy, provider_user) -> dict:
        """Phase 16: the main mother's height and pre-pregnancy weight (the
        weight-gain chart), one antenatal visit with a blood pressure on her
        pregnancy (one staff reading through the reading path), and one feature
        switched off at a second hospital (the Phase 9 "staying" hospital, which
        no login of the run belongs to). Module code through importlib."""
        import importlib  # noqa: PLC0415
        from decimal import Decimal  # noqa: PLC0415

        from momcare_platform.core.organization.models import ModuleRegistry  # noqa: PLC0415

        visits = importlib.import_module("momcare_platform.modules.pregnancy.visits.services")
        ClinicalVisit = apps.get_model("visits", "ClinicalVisit")

        if pregnancy.height_cm is None:
            pregnancy.height_cm = Decimal("158.0")
            pregnancy.pre_pregnancy_weight_kg = Decimal("54.0")
            pregnancy.pre_pregnancy_weight_source = "self_reported"
            pregnancy.save(update_fields=["height_cm", "pre_pregnancy_weight_kg", "pre_pregnancy_weight_source"])
        visit = ClinicalVisit.objects.filter(pregnancy=pregnancy).order_by("visited_at").first()
        if visit is None:
            visit, _risk = visits.record_visit(
                pregnancy,
                {
                    "visited_at": timezone.now() - timedelta(minutes=2),
                    "weight_kg": Decimal("59.5"),
                    "fundal_height_cm": Decimal("23"),
                    "fetal_heart_rate_bpm": 144,
                    "fetal_movements": "felt",
                    "oedema": "none",
                    "urine_protein": "negative",
                    "urine_glucose": "negative",
                    "notes": "API check seed visit.",
                },
                vitals={"systolic_bp": Decimal("122"), "diastolic_bp": Decimal("78"), "heart_rate": Decimal("86")},
                by=provider_user,
            )
        staying = Organization.objects.filter(owner__email=f"staying@{DOMAIN}").first()
        if staying is not None:
            ModuleRegistry.objects.update_or_create(
                organization=staying,
                module_key="appointments",
                defaults={
                    "display_name": "Appointments",
                    "is_active": False,
                    "reason": "API check seed: appointments run on paper here.",
                    "changed_at": timezone.now(),
                },
            )
        return {"visit_id": str(visit.pk), "feature_hospital_id": str(staying.pk) if staying else ""}

    def _seed_phase17(self, org, location, staff, patient) -> dict:
        """Phase 17: the care team covers the main branch (real staff invites
        require a branch for these roles; tasks and handovers are reached by
        branch); a second mother at 28+3 weeks, first seen nine weeks ago with
        no visit since, so WHO contact 3 is overdue and her GDM screen due; an
        open task to cancel; and a submitted handover from the provider to the
        nurse for Acknowledge Handover. The main mother (24 weeks) has her GDM
        screen due too. Module models through apps.get_model."""
        ClinicalTask = apps.get_model("clinical_tasks", "ClinicalTask")
        ShiftHandover = apps.get_model("clinical_tasks", "ShiftHandover")
        HandoverItem = apps.get_model("clinical_tasks", "HandoverItem")
        Patient = apps.get_model("patients", "Patient")
        Pregnancy = apps.get_model("patients", "Pregnancy")

        for member in staff.values():
            member.user.locations.add(location)
        provider, nurse = staff[settings.ROLE_PROVIDER], staff[settings.ROLE_NURSE]

        anc = Patient.objects.filter(organization=org, first_name="Rukhsana", last_name="Anc").first()
        if anc is None:
            anc = onboard_patient(
                organization=org,
                patient_data={
                    "first_name": "Rukhsana",
                    "last_name": "Anc",
                    "date_of_birth": timezone.now().date() - timedelta(days=365 * 31),
                },
                pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=28, days=3)},
            )
            Pregnancy.objects.filter(patient=anc).update(created_at=timezone.now() - timedelta(weeks=9))
        anc_pregnancy = Pregnancy.objects.get(patient=anc, status="active")

        cancel_task = ClinicalTask.objects.filter(organization=org, title="API check: task to cancel").first()
        if cancel_task is None:
            cancel_task = ClinicalTask.objects.create(
                organization=org,
                location=location,
                patient=patient,
                pregnancy=patient.current_pregnancy,
                patient_name=patient.full_name,
                title="API check: task to cancel",
                assigned_to=nurse,
                created_by=provider.user,
            )
        handover = ShiftHandover.objects.filter(organization=org, note="API check: submitted handover").first()
        if handover is None:
            now = timezone.now()
            handover = ShiftHandover.objects.create(
                organization=org,
                location=location,
                from_staff=provider,
                to_staff=nurse,
                shift_start=now - timedelta(hours=12),
                shift_end=now - timedelta(hours=1),
                note="API check: submitted handover",
                status="submitted",
                submitted_at=now - timedelta(minutes=50),
            )
            HandoverItem.objects.create(
                organization=org,
                handover=handover,
                patient=patient,
                patient_name=patient.full_name,
                situation="High blood pressure alert overnight.",
                recommendation="Recheck BP at 08:00.",
            )
        return {
            "anc_patient_id": str(anc.pk),
            "anc_pregnancy_id": str(anc_pregnancy.pk),
            "cancel_task_id": str(cancel_task.pk),
            "ack_handover_id": str(handover.pk),
            "task_due_at": (timezone.now() + timedelta(days=2)).replace(microsecond=0).isoformat(),
        }

    def _seed_phase18(self, org, location, staff) -> dict:
        """Phase 18: a mother three days after her birth (her own app account,
        ``postnatal@apicheck.test``: the runner signs My Birth Record in as
        her) with a live-born baby and a calm and a positive screening (one
        with a self-harm answer, which raised the High mental_health alert --
        her family is never emailed for it); and a mother after her birth with
        no live alert, kept for Discharge Pregnancy. Never the run's main
        mother, whose antenatal visits the web folders still record. Module
        models through apps.get_model; screenings through their own service
        (the alert comes from the real path)."""
        # importlib: core never imports modules (the import-linter contract).
        screening_services = importlib.import_module("momcare_platform.modules.pregnancy.mental_health.services")

        Patient = apps.get_model("patients", "Patient")
        Pregnancy = apps.get_model("patients", "Pregnancy")
        BirthRecord = apps.get_model("delivery", "BirthRecord")
        Newborn = apps.get_model("delivery", "Newborn")
        Screening = apps.get_model("mental_health", "MentalHealthScreening")
        provider = staff[settings.ROLE_PROVIDER].user

        def mother(first: str, last: str, *, weeks: int, born_hours_ago: int):
            patient = Patient.objects.filter(organization=org, first_name=first, last_name=last).first()
            if patient is None:
                patient = onboard_patient(
                    organization=org,
                    patient_data={
                        "first_name": first,
                        "last_name": last,
                        "date_of_birth": timezone.now().date() - timedelta(days=365 * 27),
                    },
                    pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=weeks)},
                )
            # Her latest pregnancy: a re-run finds Nadia's already discharged by the run.
            pregnancy = Pregnancy.objects.filter(patient=patient).order_by("-created_at").first()
            assert pregnancy is not None  # noqa: S101 - onboarding opened one
            birth = BirthRecord.objects.filter(pregnancy=pregnancy).first()
            if birth is None:
                birth = BirthRecord.objects.create(
                    organization=org,
                    patient=patient,
                    pregnancy=pregnancy,
                    delivered_at=timezone.now() - timedelta(hours=born_hours_ago),
                    place="this_facility",
                    mode="spontaneous_vaginal",
                    attended_by="midwife",
                    estimated_blood_loss_ml=350,
                    recorded_by=provider,
                )
                Newborn.objects.create(
                    organization=org,
                    pregnancy=pregnancy,
                    birth_record=birth,
                    outcome="live_birth",
                    sex="female",
                    birth_weight_g=3050,
                    apgar_1=8,
                    apgar_5=9,
                    resuscitated="no",
                    breastfed_within_1h="yes",
                    birth_doses={"bcg": "given", "opv0": "given", "hepb_birth": "given", "vitamin_k": "given"},
                )
            return patient, pregnancy, birth

        patient, pregnancy, birth = mother("Saima", "Postnatal", weeks=40, born_hours_ago=72)
        account = _user("postnatal@apicheck.test", settings.ROLE_PATIENT, org, first="Saima", last="Postnatal")
        if patient.user_id != account.pk:
            patient.user = account
            patient.save(update_fields=["user", "updated_at"])
        newborn = Newborn.objects.get(pregnancy=pregnancy, order=1)
        calm = [0, 0, 3, 0, 3, 3, 3, 3, 3, 3]  # EPDS option indexes: 0 points, item 10 "Never"
        positive = Screening.objects.filter(pregnancy=pregnancy, self_harm_item_score__gt=0).first()
        if positive is None:
            screening_services.record_screening(
                pregnancy, instrument="epds", answers=calm, mode="interview", by=provider
            )
            # Item 10 "Hardly ever" (1 point): a self-harm answer, so the High
            # alert is raised and the screen waits for a follow-up.
            answers = [3, 3, 3, 3, 3, 3, 3, 3, 3, 2]
            positive, _ = screening_services.record_screening(
                pregnancy, instrument="epds", answers=answers, mode="interview", by=provider
            )
        _p, discharge_pregnancy, _b = mother("Nadia", "Discharge", weeks=40, born_hours_ago=24 * 40)
        return {
            "pnc_patient_id": str(patient.pk),
            "pnc_pregnancy_id": str(pregnancy.pk),
            "newborn_id": str(newborn.pk),
            "screening_id": str(positive.pk),
            "discharge_pregnancy_id": str(discharge_pregnancy.pk),
            "pnc_visited_at": timezone.now().replace(microsecond=0).isoformat(),
            # Record Birth re-sends the seeded time: a correction within 72 hours (200).
            "pnc_delivered_at": birth.delivered_at.isoformat(),
            "_postnatal_mother_email": account.email,
        }

    def _seed_phase19(self, org, location, staff, patient, pregnancy) -> dict:
        """Phase 19: the main mother (24 weeks) has her family_access consent, a
        birth plan on her pregnancy (staff read and review it), a husband
        following her with two views (``family@apicheck.test``, the runner's
        family login), and a pending invitation to a brand-new family account
        for Verify/Accept Family Invitation (its token is minted here: it
        depends on the grant's state). Teleconsult: a free video slot of the
        provider for Book Video Appointment, and her video appointment starting
        in ten minutes, so both join links answer inside their window. Times the
        app would send (a movement session, contractions) are given as vars:
        they must fall in the last 30 days. Module code through importlib."""
        from momcare_platform.core.patients import emergency_contacts  # noqa: PLC0415
        from momcare_platform.core.patients.consents import has_consent, record_consent  # noqa: PLC0415

        family_emails = importlib.import_module("momcare_platform.modules.pregnancy.family.emails")
        BirthPlan = apps.get_model("companion", "BirthPlan")
        Grant = apps.get_model("family", "FamilyAccessGrant")
        Slot = apps.get_model("appointments", "AvailabilitySlot")
        Appointment = apps.get_model("appointments", "Appointment")
        provider = staff[settings.ROLE_PROVIDER]
        mother = patient.user

        if not has_consent(mother, "family_access"):
            record_consent(
                purpose="family_access",
                status="granted",
                recorded_by=mother,
                recorded_via="patient_app",
                user=mother,
                note="API check seed",
            )
        contact = emergency_contacts.contacts_for(patient)[0]
        if not BirthPlan.objects.filter(pregnancy=pregnancy).exists():
            BirthPlan.objects.create(
                user=mother,
                organization=org,
                patient=patient,
                pregnancy=pregnancy,
                planned_place="momcare_hospital",
                planned_organization=org,
                planned_facility_name=org.name,
                attendant="midwife",
                transport="hired_vehicle",
                transport_contact_name="Imran",
                transport_contact_phone="03001112233",
                money_set_aside="partly",
                companion_name="Bilal Ahmed",
                companion_phone="03007654321",
                items_ready=["maternal_record", "baby_cloths"],
                emergency_contact_ids=[str(contact.pk)],
                edited_at=timezone.now(),
            )

        follower = _user(f"family@{DOMAIN}", settings.ROLE_FAMILY_MEMBER, None, first="Bilal", last="Ahmed")
        active = Grant.objects.filter(patient_user=mother, family_user=follower, status="active").first()
        if active is None:
            active = Grant.objects.create(
                patient_user=mother,
                family_user=follower,
                invite_email=follower.email,
                name="Bilal Ahmed",
                relation="Husband",
                scopes=["pregnancy_progress", "alerts"],
                status="active",
                accepted_at=timezone.now(),
            )
        newcomer = User.objects.filter(email=f"newfamily@{DOMAIN}").first()
        if newcomer is None:
            newcomer = User.objects.create_user(
                email=f"newfamily@{DOMAIN}",
                password=None,
                first_name="Zainab",
                last_name="Ahmed",
                role=Role.objects.get(code=settings.ROLE_FAMILY_MEMBER),
                requires_password_reset=True,
            )
        pending = Grant.objects.filter(patient_user=mother, family_user=newcomer).order_by("-created_at").first()
        if pending is None:
            pending = Grant.objects.create(
                patient_user=mother,
                family_user=newcomer,
                invite_email=newcomer.email,
                name="Zainab Ahmed",
                relation="Sister",
                scopes=["appointments", "birth_plan"],
                status="pending",
            )

        now = timezone.now()
        free_start = (now + timedelta(days=6)).replace(minute=0, second=0, microsecond=0)
        free = Slot.objects.filter(staff=provider, starts_at=free_start).first() or Slot.objects.create(
            organization=org,
            location=location,
            staff=provider,
            starts_at=free_start,
            ends_at=free_start + timedelta(minutes=20),
            appointment_type="review",
            mode="video",
            created_by=provider.user,
        )
        call = Appointment.objects.filter(
            patient=patient, mode="video", status="booked", slot__starts_at__gt=now
        ).first()
        if call is None:
            soon = now.replace(second=0, microsecond=0) + timedelta(minutes=10)
            soon_slot = Slot.objects.create(
                organization=org,
                location=location,
                staff=provider,
                starts_at=soon,
                ends_at=soon + timedelta(minutes=20),
                appointment_type="review",
                mode="video",
                created_by=provider.user,
            )
            call = Appointment.objects.create(
                organization=org,
                patient=patient,
                pregnancy=pregnancy,
                slot=soon_slot,
                location=location,
                staff=provider,
                appointment_type="review",
                starts_at=soon_slot.starts_at,
                ends_at=soon_slot.ends_at,
                booked_by=mother,
                mode="video",
                video_provider="jitsi",
                video_room="0123456789abcdef0123456789abcdef",
                video_terms_version=settings.MOMCARE_VIDEO_TERMS_VERSIONS[-1],
                video_terms_acknowledged_at=now,
                video_terms_acknowledged_by=mother,
            )
        video_start = (now + timedelta(days=8)).replace(minute=0, second=0, microsecond=0)
        started = now - timedelta(minutes=45)
        contraction = [started + timedelta(minutes=5 * i) for i in range(3)]
        return {
            "family_grant_id": str(active.pk),
            "family_invite_id": str(pending.pk),
            "family_invite_token": family_emails.invite_token(pending) if pending.status == "pending" else "",
            "mother_contact_id": str(contact.pk),
            "video_slot_id": str(free.pk),
            "video_appointment_id": str(call.pk),
            "video_slot_starts_at": video_start.isoformat(),
            "video_slot_ends_at": (video_start + timedelta(minutes=20)).isoformat(),
            # Today, never yesterday: she is exactly 24+0 today and the log counts
            # gestation on the session's own day (23+6 yesterday is "too early").
            "movement_started_at": max(
                now - timedelta(minutes=50),
                timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0),
            ).isoformat(),
            **{f"contraction_{i}_start": c.isoformat() for i, c in enumerate(contraction, start=1)},
            **{
                f"contraction_{i}_end": (c + timedelta(seconds=55)).isoformat()
                for i, c in enumerate(contraction, start=1)
            },
            "_family_member_email": follower.email,
        }

    def _seed_phase20(self, org, staff, platform) -> dict:
        """Phase 20: three support requests from the hospital's nurse (one the
        console works on, one she closes, one whose opening message the console
        redacts), a published announcement for the hospital portal, the NGO
        portal and her app, and the platform admin's id (Assign Support
        Request). Content needs no seed: the console folder drafts, approves and
        publishes its own versions; the weekly content and tips are seeded by
        migrations. No crisis helpline is seeded, even here: Get Crisis Helplines
        answers ``null`` until a platform admin enters one."""
        from momcare_platform.core.support.models import Announcement, SupportMessage, SupportTicket  # noqa: PLC0415

        nurse = staff[settings.ROLE_NURSE].user

        def ticket(subject: str, body: str) -> SupportTicket:
            found = SupportTicket.objects.filter(requester=nurse, subject=subject).first()
            if found is not None and found.status != SupportTicket.STATUS_CLOSED:
                return found
            found = SupportTicket.objects.create(
                requester=nurse,
                requester_name=nurse.get_full_name(),
                requester_email=nurse.email,
                requester_role=settings.ROLE_NURSE,
                organization=org,
                tenant_name=org.name,
                subject=subject,
                category=SupportTicket.CATEGORY_BUG,
            )
            SupportMessage.objects.create(
                ticket=found, organization=org, author=nurse, author_name=nurse.get_full_name(), body=body
            )
            return found

        worked = ticket("The weekly report export is slow", "The export takes several minutes since Monday.")
        closable = ticket("A question about invitations", "Do invitation links expire?")
        redacted = ticket("Sign-in problem on the ward tablet", "The tablet signs out every few minutes.")
        announcement = Announcement.objects.filter(title="API check: planned maintenance").first()
        if announcement is None:
            announcement = Announcement.objects.create(
                title="API check: planned maintenance",
                body="MomCare will be unavailable for 15 minutes on Sunday at 02:00 for planned maintenance.",
                severity=Announcement.SEVERITY_MAINTENANCE,
                audience_portals=["hospital", "ngo", "patient_app"],
                status=Announcement.STATUS_PUBLISHED,
                created_by=platform,
                published_by=platform,
                published_at=timezone.now(),
                starts_at=timezone.now() - timedelta(minutes=5),
            )
        first_message = redacted.messages.order_by("created_at").first()
        assert first_message is not None  # every seeded request is opened with a message
        return {
            "support_ticket_id": str(worked.pk),
            "closable_ticket_id": str(closable.pk),
            "redact_ticket_id": str(redacted.pk),
            "redact_message_id": str(first_message.pk),
            "announcement_id": str(announcement.pk),
            "platform_admin_id": str(platform.pk),
        }

    def _seed_phase21(self, org) -> dict:
        """Phase 21: NGO field work. A field worker of the API Check Bands NGO
        (``field-worker@apicheck.test``), a published visit checklist, six women
        in the NGO's register (each with her consent, registered through the
        field app's own service), a home visit with a screening, three referrals
        to the API Check Hospital (one the hospital acknowledges and moves on, one
        it enrols through the onboarding form, one the NGO cancels) and an open
        feedback survey with four anonymous answers. Every row is keyed on a fixed
        client id, so a second run finds them (the sync rule itself)."""
        import uuid  # noqa: PLC0415

        from momcare_platform.core.geo.models import AdminArea  # noqa: PLC0415
        from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

        # Core never imports modules (import-linter): reached by name.
        services = importlib.import_module("momcare_platform.modules.pregnancy.community.services")
        referrals = importlib.import_module("momcare_platform.modules.pregnancy.community.referrals")
        surveys = importlib.import_module("momcare_platform.modules.pregnancy.outreach.surveys")
        FieldSync = importlib.import_module("momcare_platform.modules.pregnancy.community.sync").FieldSync
        VisitChecklist = apps.get_model("community", "VisitChecklist")
        Survey = apps.get_model("outreach", "Survey")
        SurveyResponse = apps.get_model("outreach", "SurveyResponse")

        ngo = Ngo.objects.get(name="API Check Bands NGO")
        worker = _user(f"field-worker@{DOMAIN}", settings.ROLE_NGO_FIELD_WORKER, None, first="Rubina", last="Kausar")
        if worker.ngo_id != ngo.pk:
            worker.ngo = ngo
            worker.save(update_fields=["ngo", "updated_at"])

        def fixed(n: int) -> uuid.UUID:
            return uuid.UUID(f"21000000-0000-4000-8000-{n:012d}")

        checklist = VisitChecklist.objects.filter(ngo=ngo, name="Antenatal home visit").order_by("-version").first()
        if checklist is None:
            checklist = services.create_checklist(
                ngo,
                name="Antenatal home visit",
                description="The NGO's own questions (an API-check example, not a clinical protocol).",
                phase="antenatal",
                items=[
                    {"code": "ifa_tablets", "label": "Taking iron-folic acid tablets?", "type": "yes_no"},
                    {"code": "meals_yesterday", "label": "Meals yesterday", "type": "number", "min": 0, "max": 10},
                ],
                by=ngo.admin_user,
            )
        if checklist.status == VisitChecklist.STATUS_DRAFT:
            services.publish_checklist(checklist)

        consent = {"status": "granted", "method": "verbal", "text_version": "2026-12-04"}
        punjab = AdminArea.objects.get(code="PK-PB")
        expected = (timezone.localdate() + timedelta(days=120)).replace(day=1)

        def member(n: int, name: str, **extra):
            found, _ = services.create_member(
                ngo,
                data={
                    "name": name,
                    "phone": f"0345{n:07d}",
                    "country_code": "PK",
                    "admin1": punjab,
                    "village": "Chak 12 GB",
                    "age_years": 20 + n,
                    "expected_delivery_month": expected,
                    **extra,
                },
                consent={**consent, "home_location": "home_latitude" in extra},
                by=worker,
                via="field_app",
                client_id=fixed(n),
            )
            return found

        main = member(1, "Shazia Parveen", home_latitude=Decimal("31.418700"), home_longitude=Decimal("73.079100"))
        withdraws = member(2, "Rukhsana Bibi")
        portal_referral = member(3, "Saima Akhtar")
        enrols = member(4, "Kausar Parveen")
        worked = member(5, "Farzana Bibi")
        cancelled = member(6, "Nusrat Jabeen")

        field = FieldSync(worker)
        visit = field.handle(
            {
                "type": "visit",
                "client_id": str(fixed(101)),
                "member": str(main.pk),
                "visited_at": (timezone.now() - timedelta(hours=2)).isoformat(),
                "phase": "antenatal",
                "checkin": {"method": "gps", "latitude": "31.418900", "longitude": "73.079200", "accuracy_m": 12},
                "checklist": str(checklist.pk),
                "answers": {"ifa_tablets": True, "meals_yesterday": 3},
                "danger_signs": [],
                "screening": {"systolic_bp": 124, "diastolic_bp": 80, "hemoglobin": "10.6"},
                "outcome": "advice",
                "notes": "Counselled on iron tablets.",
            }
        )
        ack = {"acknowledged": True, "method": "verbal", "text_version": "2026-12-04"}

        def referral(n: int, woman, **extra):
            found, _ = referrals.send(
                ngo=ngo,
                member=woman,
                to_organization_id=org.pk,
                consent=ack,
                by=worker,
                client_id=fixed(200 + n),
                **extra,
            )
            return found

        to_work = referral(1, worked, urgency="urgent", signs=["fever"], note="Fever for two days.")
        to_enrol = referral(2, enrols, note="First pregnancy, not registered anywhere.")
        to_cancel = referral(3, cancelled, note="Wants a check-up.")

        survey = Survey.objects.filter(ngo=ngo, title="Home visit feedback").first()
        if survey is None:
            survey = surveys.create_survey(
                ngo,
                title="Home visit feedback",
                description="Two minutes; your answers do not carry your name.",
                questions=[
                    {"code": "satisfied", "text": "How satisfied are you with the visits?", "type": "rating"},
                    {"code": "again", "text": "Would you recommend the visits?", "type": "yes_no"},
                    {"code": "comment", "text": "Anything we should change?", "type": "text"},
                ],
                audience=Survey.AUDIENCE_ALL_MEMBERS,
                programme_id=None,
                by=ngo.admin_user,
            )
            surveys.open_survey(survey)
        for n, woman in enumerate((withdraws, portal_referral, enrols, worked), start=1):
            if not SurveyResponse.objects.filter(survey=survey, client_id=fixed(300 + n)).exists():
                surveys.submit(
                    survey,
                    member=woman,
                    answers={"satisfied": 4 + n % 2, "again": True, "comment": "The worker was kind."},
                    channel=SurveyResponse.CHANNEL_FIELD_WORKER,
                    client_id=fixed(300 + n),
                )
        main.refresh_from_db()
        return {
            "_field_worker_email": worker.email,
            "field_worker_id": str(worker.pk),
            "ngo_checklist_id": str(checklist.pk),
            "community_member_id": str(main.pk),
            "community_member_2_id": str(withdraws.pk),
            "community_member_3_id": str(portal_referral.pk),
            "community_member_updated_at": main.updated_at.isoformat(),
            "community_expected_month": expected.strftime("%Y-%m"),
            "community_enrol_lmp": (timezone.localdate() - timedelta(weeks=10)).isoformat(),
            "home_visit_id": visit.id or "",
            "community_referral_id": str(to_work.pk),
            "ngo_referral_id": str(to_work.pk),
            "community_referral_enrol_id": str(to_enrol.pk),
            "ngo_referral_cancel_id": str(to_cancel.pk),
            "survey_id": str(survey.pk),
            "field_since": timezone.now().isoformat(),
        }

    def _seed_phase22(self, org) -> dict:
        """Phase 22: NGO operations. For the crew's app: a second ambulance of
        the API Check Bands NGO (``API-AMB-02``) whose driver is the seed's field
        worker, already dispatched on an SOS case (so its positions are
        accepted). A supply item with stock (the field app's distribution), and
        an open emergency referral of the NGO to the API Check Hospital (the
        portal opens an NGO-owned case from it). Idempotent: every row is found
        again by a fixed key on a second run."""
        import uuid  # noqa: PLC0415

        from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

        # Core never imports modules (import-linter): reached by name.
        emergency_services = importlib.import_module("momcare_platform.modules.pregnancy.emergencies.services")
        community = importlib.import_module("momcare_platform.modules.pregnancy.community.services")
        referrals = importlib.import_module("momcare_platform.modules.pregnancy.community.referrals")
        supplies = importlib.import_module("momcare_platform.modules.pregnancy.supplies.services")
        Ambulance = apps.get_model("emergencies", "Ambulance")
        CrewMember = apps.get_model("emergencies", "CrewMember")
        EmergencyCase = apps.get_model("emergencies", "EmergencyCase")
        SupplyItem = apps.get_model("supplies", "SupplyItem")
        AdminArea = apps.get_model("geo", "AdminArea")

        ngo = Ngo.objects.get(name="API Check Bands NGO")
        ngo_admin = ngo.admin_user
        punjab = AdminArea.objects.get(code="PK-PB")
        worker = User.objects.get(email=f"field-worker@{DOMAIN}")

        def fixed(n: int) -> uuid.UUID:
            return uuid.UUID(f"22000000-0000-4000-8000-{n:012d}")

        ambulance, _ = Ambulance.objects.get_or_create(
            ngo=ngo,
            registration_number="API-AMB-02",
            is_active=True,
            defaults={"vehicle_type": "bls", "capacity": 1, "base_admin1": punjab, "base_address": "Rescue post 2"},
        )
        driver, _ = CrewMember.objects.get_or_create(
            ngo=ngo,
            user=worker,
            is_active=True,
            defaults={"name": "Rubina Kausar", "role": "driver", "phone": "03007654321", "ambulance": ambulance},
        )
        mother = _user(f"sos-crew@{DOMAIN}", settings.ROLE_PATIENT, None, first="Hina", last="Bibi")
        case = EmergencyCase.objects.filter(patient_user=mother).order_by("-requested_at").first()
        if case is None:
            case, _created = emergency_services.send_sos(
                mother,
                acknowledged=True,
                latitude=Decimal("31.549700"),
                longitude=Decimal("74.343600"),
                accuracy_m=20,
                address="House 7, Street 2, Garhi Shahu, Lahore",
                callback_phone="03007778899",
                country_code="PK",
                admin1=punjab,
            )
        if case.status == EmergencyCase.STATUS_REQUESTED:
            emergency_services.accept(case, ngo_id=ngo.pk, by=ngo_admin)
            emergency_services.set_destination(case, ngo_id=ngo.pk, by=ngo_admin, organization_id=org.pk)
            emergency_services.advance(case, action="dispatch", ngo_id=ngo.pk, by=ngo_admin, ambulance_id=ambulance.pk)

        item = SupplyItem.objects.filter(ngo=ngo, name="API Check iron-folic acid", is_active=True).first()
        if item is None:
            item = supplies.create_item(
                ngo,
                data={
                    "name": "API Check iron-folic acid",
                    "category": "ifa_tablets",
                    "unit": "tablet",
                    "reorder_level": 50,
                },
                by=ngo_admin,
            )
        supplies.record_movement(
            item, kind="receive", quantity=500, by=ngo_admin, batch_number="IFA-2026-12", client_id=fixed(1)
        )

        consent = {"status": "granted", "method": "verbal", "text_version": "2026-12-04", "home_location": True}
        woman, _ = community.create_member(
            ngo,
            data={
                "name": "Shabana Kausar",
                "phone": "03451230099",
                "country_code": "PK",
                "admin1": punjab,
                "village": "Chak 7",
                "age_years": 27,
                "home_latitude": Decimal("31.402100"),
                "home_longitude": Decimal("73.091800"),
            },
            consent=consent,
            by=worker,
            via="field_app",
            client_id=fixed(2),
        )
        emergency_referral, _ = referrals.send(
            ngo=ngo,
            member=woman,
            to_organization_id=org.pk,
            urgency="emergency",
            signs=["vaginal_bleeding"],
            note="Heavy bleeding at home; family arranging transport.",
            consent={"acknowledged": True, "method": "verbal", "text_version": "2026-12-04"},
            by=worker,
            client_id=fixed(3),
        )
        return {
            "crew_ambulance_id": str(ambulance.pk),
            "seed_crew_member_id": str(driver.pk),
            "crew_case_id": str(case.pk),
            "supply_item_id": str(item.pk),
            "emergency_referral_id": str(emergency_referral.pk),
        }

    def _seed_phase23(self, org, platform, admin) -> dict:
        """Phase 23: a plan and the API Check Hospital's active subscription with
        last month's invoice issued (the hospital's Organization requests read
        it) and a draft from the month before (Void Invoice); a second approved
        hospital on a trial (the console's subscription and invoice requests);
        a few AI usage rows; two bulk imports of the hospital -- a dry run with
        one bad row and a clean one to run. Idempotent."""
        import types  # noqa: PLC0415

        from momcare_platform.core.ai.models import AIUsageEvent  # noqa: PLC0415
        from momcare_platform.core.billing import services as billing  # noqa: PLC0415
        from momcare_platform.core.billing import usage as billing_usage  # noqa: PLC0415
        from momcare_platform.core.billing.models import Invoice, Plan, Subscription  # noqa: PLC0415
        from momcare_platform.core.bulk_import import services as imports  # noqa: PLC0415
        from momcare_platform.core.bulk_import.models import ImportJob  # noqa: PLC0415

        plan, _ = Plan.objects.get_or_create(
            code="api-check-standard",
            defaults={
                "name": "Standard",
                "description": "Up to 500 active pregnancies; readings priced above 20,000 a month.",
                "monthly_price": Decimal("25000.00"),
                "included": {"active_pregnancies": 500, "readings": 20000, "staff_seats": 60},
                "unit_prices": {"readings": "0.50"},
                "feature_keys": ["appointments", "nutrition", "antenatal_visits"],
            },
        )
        Subscription.objects.get_or_create(
            organization=org, defaults={"plan": plan, "status": "active", "billing_email": f"billing@{DOMAIN}"}
        )
        today = timezone.now().date()
        last_month = billing_usage.Month.of(today.replace(day=1) - timedelta(days=1))
        month_before = billing_usage.Month.of(last_month.first_day - timedelta(days=1))
        # A month before a hospital registered is never invoiced (review batch
        # 63): the demo hospital is dated before both demo months.
        if timezone.localdate(org.created_at) > month_before.first_day:
            type(org).objects.filter(pk=org.pk).update(
                created_at=timezone.make_aware(datetime.combine(month_before.first_day, time.min))
            )
            org.refresh_from_db()
        issued = Invoice.objects.filter(organization=org, period_start=last_month.first_day).first()
        if issued is None:
            issued = billing.issue(billing.create_draft(org, last_month, by=platform), by=platform)
        draft = Invoice.objects.filter(organization=org, period_start=month_before.first_day).first()
        if draft is None:
            draft = billing.create_draft(org, month_before, by=platform)

        owner = _user(f"billing-owner@{DOMAIN}", settings.ROLE_HOSPITAL_ADMIN, first="Owner", last="Billing")
        clinic = Organization.objects.filter(owner=owner).first()
        if clinic is None:
            clinic = Organization.objects.create(
                name="API Check Trial Clinic",
                owner=owner,
                status=Organization.STATUS_APPROVED,
                email=f"info-trial@{DOMAIN}",
                phone="0512223344",
                city="Rawalpindi",
                state="Punjab",
                country="Pakistan",
                country_code="PK",
            )
        owner.organization = clinic
        owner.save()
        Subscription.objects.get_or_create(
            organization=clinic,
            defaults={"plan": plan, "status": "trialing", "trial_ends_on": today + timedelta(days=30)},
        )

        if not AIUsageEvent.objects.filter(organization=org).exists():
            for feature, ok, cost in (
                ("summary", True, Decimal("0.00042")),
                ("care_plan", True, None),
                ("reading_advice", False, None),
            ):
                AIUsageEvent.objects.create(
                    organization=org,
                    feature=feature,
                    model="google/gemini-2.5-flash-lite",
                    ok=ok,
                    status_code=200 if ok else 502,
                    prompt_tokens=900,
                    completion_tokens=180,
                    total_tokens=1080,
                    cost=cost,
                    latency_ms=1400,
                )

        request = types.SimpleNamespace(user=admin)

        def job(filename: str, text: str) -> ImportJob:
            found = ImportJob.objects.filter(organization=org, original_filename=filename).first()
            return found or imports.create_job(kind="staff", data=text.encode(), filename=filename, request=request)

        location = org.locations.order_by("name").first()
        header = "email,first_name,last_name,phone,role_code,locations"
        bad = job(
            "api-check-staff-with-an-error.csv",
            f"{header}\nbulk.nurse@{DOMAIN},Mehwish,Akram,,nurse,{location.name}\n"
            f"bulk.second@{DOMAIN},Sadia,Noor,,surgeon,{location.name}\n",
        )
        clean = job(
            "api-check-staff.csv",
            f"{header}\nbulk.provider@{DOMAIN},Nadia,Farooq,,provider,{location.name}\n",
        )
        return {
            "plan_id": str(plan.pk),
            "plan_code": plan.code,
            "invoice_id": str(issued.pk),
            "void_invoice_id": str(draft.pk),
            "billing_hospital_id": str(clinic.pk),
            "invoice_month": last_month.label,
            "import_job_id": str(bad.pk),
            "runnable_import_job_id": str(clean.pk),
        }
