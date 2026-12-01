"""Shared set-up for the Phase 8 clinical-workflow tests (symptoms, adherence,
appointments, guidance, home): two hospitals, because isolation is the point.

``clinic`` re-uses Phase 6's ``enrolled_mother`` (an active pregnancy and her
own app account), assigns hospital A's provider to her pregnancy, and adds a
second mother at the same hospital (patient-to-patient isolation) plus one at
hospital B (tenant isolation).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.conf import settings

from momcare_platform.core.media.tests.fixtures import MOTHER_PASSWORD, enrolled_mother


@pytest.fixture
def clinic(make_hospital, make_staff, auth):
    a = make_hospital("Clinic Hospital")
    b = make_hospital("Faraway Hospital")
    provider = make_staff(a.org, settings.ROLE_PROVIDER, "provider@clinic.test")
    nurse = make_staff(a.org, settings.ROLE_NURSE, "nurse@clinic.test")
    other_provider = make_staff(b.org, settings.ROLE_PROVIDER, "far-provider@faraway.test")
    patient = enrolled_mother(a.org, "mother@clinic.test")
    neighbour = enrolled_mother(a.org, "neighbour@clinic.test", first_name="Hina")
    other_patient = enrolled_mother(b.org, "mother@faraway.test", first_name="Sana")
    # Fresh from the database: onboarding leaves the date of birth as the
    # string it was given on the in-memory object.
    patient.refresh_from_db()
    pregnancy = patient.current_pregnancy
    pregnancy.provider = provider.staff
    pregnancy.save(update_fields=["provider", "updated_at"])
    return SimpleNamespace(
        a=a,
        b=b,
        provider=provider,
        nurse=nurse,
        other_provider=other_provider,
        patient=patient,
        pregnancy=pregnancy,
        location=patient.location,
        neighbour=neighbour,
        other_patient=other_patient,
        admin_auth=auth(a.admin.email),
        provider_auth=auth(provider.email),
        nurse_auth=auth(nurse.email),
        other_auth=auth(b.admin.email),
        other_provider_auth=auth(other_provider.email),
        mother_auth=auth("mother@clinic.test", MOTHER_PASSWORD),
        neighbour_auth=auth("neighbour@clinic.test", MOTHER_PASSWORD),
        other_mother_auth=auth("mother@faraway.test", MOTHER_PASSWORD),
    )
