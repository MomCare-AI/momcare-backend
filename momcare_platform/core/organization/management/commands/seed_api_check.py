"""Seed one complete test hospital so the Postman collections can be run end to end.

Used by ``scripts/api_check/run.py`` (newman). Prints a JSON object of the
collection variables (ids) and the login emails, which the runner feeds to
newman as ``--env-var`` values.

Refuses to run with DEBUG off: it creates accounts with a known password and
must never touch a real deployment's data. Idempotent: re-running reuses the
hospital (looked up by its admin's email) and adds nothing twice.
"""

import json
from datetime import timedelta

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

        return {
            "password": PASSWORD,
            "logins": {
                "hospital_admin": admin.email,
                "provider": staff["provider"].user.email,
                "nurse": staff["nurse"].user.email,
                "care_manager": staff["care_manager"].user.email,
                "platform_admin": platform.email,
                "patient": patient_user.email,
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
            },
        }
