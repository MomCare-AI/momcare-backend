"""Shared set-up for the Phase 6 API tests (documents here, lab reviews in
modules/pregnancy/labs). Two hospitals, because isolation is the point."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.utils import timezone

from momcare_platform.core.patients.consents import record_consent
from momcare_platform.core.patients.models import CONSENT_DOCUMENT_STORAGE, CONSENT_GRANTED, CONSENT_WITHDRAWN
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.users.models import Role, User

MOTHER_PASSWORD = "MotherPass!2026"


def enrolled_mother(org, email: str, first_name: str = "Ayesha"):
    """A woman with an active pregnancy at ``org`` and her own app account."""
    patient = onboard_patient(
        organization=org,
        patient_data={"first_name": first_name, "last_name": "Khan", "date_of_birth": "1996-04-12"},
        pregnancy_data={"lmp": timezone.now().date() - timedelta(weeks=20)},
    )
    user = User.objects.create_user(
        email=email,
        password=MOTHER_PASSWORD,
        first_name=first_name,
        last_name="Khan",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
    )
    user.organization = org
    user.is_email_verified = True
    user.save(update_fields=["organization", "is_email_verified", "updated_at"])
    patient.user = user
    patient.save(update_fields=["user", "updated_at"])
    return patient


def consent(patient, *, granted: bool = True, by=None):
    record_consent(
        purpose=CONSENT_DOCUMENT_STORAGE,
        status=CONSENT_GRANTED if granted else CONSENT_WITHDRAWN,
        recorded_by=by,
        recorded_via="staff",
        patient=patient,
    )


@pytest.fixture
def world(make_hospital, make_staff, auth):
    a = make_hospital("Docs Hospital")
    b = make_hospital("Other Hospital")
    provider = make_staff(a.org, settings.ROLE_PROVIDER, "provider@docs.test")
    nurse = make_staff(a.org, settings.ROLE_NURSE, "nurse@docs.test")
    patient = enrolled_mother(a.org, "mother@docs.test")
    other_patient = enrolled_mother(b.org, "mother@other.test", first_name="Sana")
    return SimpleNamespace(
        a=a,
        b=b,
        provider=provider,
        nurse=nurse,
        patient=patient,
        pregnancy=patient.current_pregnancy,
        other_patient=other_patient,
        admin_auth=auth(a.admin.email),
        provider_auth=auth(provider.email),
        nurse_auth=auth(nurse.email),
        other_auth=auth(b.admin.email),
        mother_auth=auth("mother@docs.test", MOTHER_PASSWORD),
        other_mother_auth=auth("mother@other.test", MOTHER_PASSWORD),
    )
