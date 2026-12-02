"""Shared helpers for the Phase 10A tests (NGO tenant and band programme)."""

from __future__ import annotations

import io
from datetime import date, timedelta
from types import SimpleNamespace

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from PIL import Image

from momcare_platform.core.geo.models import AdminArea
from momcare_platform.core.ngo.models import Ngo, NgoServiceArea
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.users.models import Role, User

PASSWORD = "NgoPass!2026"
MOTHER_PASSWORD = "MotherPass!2026"

# Words that must never appear as a key in an NGO response (the hard data rule).
CLINICAL_KEYS = {
    "systolic_bp",
    "diastolic_bp",
    "heart_rate",
    "spo2",
    "temperature",
    "body_temp_f",
    "hemoglobin",
    "blood_glucose",
    "risk_level",
    "final_risk_level",
    "risk",
    "readings",
    "reading",
    "vitals",
    "gravida",
    "para",
    "obstetric_history",
    "notes",
    "note_text",
    "pregnancy",
    "pregnancy_id",
    "patient",
    "patient_id",
    "edd",
    "lmp",
    "gestational_age",
    "alerts",
    "alert",
    "mrn",
    "national_id",
    "date_of_birth",
    "assigned_pregnancy",
}


def keys_in(payload) -> set[str]:
    found: set[str] = set()
    if isinstance(payload, dict):
        for key, value in payload.items():
            found.add(key)
            found |= keys_in(value)
    elif isinstance(payload, list):
        for item in payload:
            found |= keys_in(item)
    return found


def punjab() -> AdminArea:
    return AdminArea.objects.get(code="PK-PB")


def sindh() -> AdminArea:
    return AdminArea.objects.get(code="PK-SD")


def district(name: str, province: AdminArea | None = None) -> AdminArea:
    province = province or punjab()
    row, _ = AdminArea.objects.get_or_create(
        country_id=province.country_id,
        level=AdminArea.LEVEL_2,
        parent=province,
        name=name,
        defaults={"source": AdminArea.SOURCE_SEED},
    )
    return row


_counter = {"n": 0}


def make_ngo(
    name: str = "Hope Foundation",
    *,
    status: str = Ngo.STATUS_VERIFIED,
    admin_email: str | None = None,
    areas: list[tuple[AdminArea, AdminArea | None]] | None = None,
    band_code: str | None = None,
):
    _counter["n"] += 1
    slug = "".join(ch for ch in name.lower() if ch.isalnum())
    ngo = Ngo.objects.create(
        name=name,
        email=f"info@{slug}.test",
        phone="0421234567",
        country_code="PK",
        country="Pakistan",
        admin1=punjab(),
        address="12 Mall Road",
        registration_authority="Registrar of Societies",
        registration_type="Registered Society",
        registration_number=f"RS-{_counter['n']:04d}",
        registration_date=date(2015, 3, 1),
        rep_name="Zara Ahmed",
        rep_national_id="35202-1234567-1",
        rep_designation="Director",
        rep_email=f"zara@{slug}.test",
        rep_phone="03001234567",
        status=status,
        band_code=band_code or f"T{_counter['n']}",
    )
    admin = User.objects.create_user(
        email=admin_email or f"admin@{slug}.test",
        password=PASSWORD,
        first_name="Zara",
        last_name="Ahmed",
        role=Role.objects.get(code=settings.ROLE_NGO_ADMIN),
        ngo=ngo,
    )
    ngo.admin_user = admin
    ngo.save(update_fields=["admin_user", "updated_at"])
    for admin1, admin2 in areas if areas is not None else [(punjab(), None)]:
        NgoServiceArea.objects.create(ngo=ngo, country_code="PK", admin1=admin1, admin2=admin2)
    return SimpleNamespace(ngo=ngo, admin=admin, password=PASSWORD)


def make_coordinator(ngo: Ngo, email: str) -> User:
    return User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name="Sana",
        last_name="Coordinator",
        role=Role.objects.get(code=settings.ROLE_NGO_COORDINATOR),
        ngo=ngo,
    )


def make_app_mother(email: str, first_name: str = "Ayesha") -> User:
    """A woman who signed up in the app and is enrolled at no hospital yet."""
    return User.objects.create_user(
        email=email,
        password=MOTHER_PASSWORD,
        first_name=first_name,
        last_name="Bibi",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
    )


def enrol(user: User, hospital):
    """Her hospital takes her on: a patient record linked to her account."""
    patient = onboard_patient(
        organization=hospital.org,
        patient_data={"first_name": user.first_name, "last_name": user.last_name},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=24)},
    )
    user.organization = hospital.org
    user.save(update_fields=["organization", "updated_at"])
    patient.user = user
    patient.save(update_fields=["user", "updated_at"])
    return patient


def png_file(name: str = "certificate.png") -> SimpleUploadedFile:
    buffer = io.BytesIO()
    Image.new("RGB", (120, 80), "white").save(buffer, format="PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


def application_form(**overrides) -> dict:
    """A complete, valid multipart application."""
    data = {
        "name": "Roshni Health Trust",
        "email": "info@roshni.test",
        "phone": "0421234567",
        "website": "https://roshni.test",
        "country_code": "PK",
        "admin1": str(punjab().pk),
        "address": "45 Canal Road, Lahore",
        "registration_authority": "Registrar of Societies",
        "registration_type": "Registered Society",
        "registration_number": "RS-2015-778",
        "registration_date": "2015-03-01",
        "ntn": "1234567-8",
        "rep_name": "Zara Ahmed",
        "rep_national_id": "35202-1234567-1",
        "rep_designation": "Director",
        "rep_email": "zara@roshni.test",
        "rep_phone": "03001234567",
        "service_areas": f'[{{"admin1": {punjab().pk}}}]',
        "declaration_accepted": "true",
        "registration_certificate": png_file("registration.png"),
        "authorization_letter": png_file("authorisation.png"),
    }
    data.update(overrides)
    return {k: v for k, v in data.items() if v is not None}
