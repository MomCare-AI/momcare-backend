"""Phase 11 set-up: a sending hospital, a receiving one, and a bystander.

The mother at the sender has the record a transfer has to carry: a High
reading (so a risk assessment and a live alert), the sender's band on her
pregnancy, a future and a past appointment, a document, a patient-level and an
organisation-level data bound, consents, an emergency contact, a symptom report
and an instruction.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.core.files.base import ContentFile
from django.utils import timezone

from momcare_platform.core.locations.models import Location
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.tests.fixtures import MOTHER_PASSWORD, enrolled_mother
from momcare_platform.core.patients import emergency_contacts
from momcare_platform.core.patients.consents import record_consent
from momcare_platform.modules.pregnancy.appointments.models import Appointment, AvailabilitySlot
from momcare_platform.modules.pregnancy.guidance.services import create_instruction
from momcare_platform.modules.pregnancy.symptoms.services import create_report
from momcare_platform.modules.pregnancy.vitals.models import DataBound, Device, VitalReading

HIGH_READING = {
    "systolic_bp": 185,
    "diastolic_bp": 125,
    "body_temp_f": Decimal("103.0"),
    "heart_rate": 130,
    "hemoglobin": Decimal("6.0"),
    "blood_glucose": 250,
    "stress_score": 9,
    "phys_activity_score": 1,
}


def record_reading(pregnancy, *, minutes_ago: int = 5, **values):
    return VitalReading.objects.create(
        pregnancy=pregnancy,
        source=VitalReading.SOURCE_MANUAL,
        recorded_at=timezone.now() - timedelta(minutes=minutes_ago),
        **(values or HIGH_READING),
    )


def post(client, url, headers, body=None):
    return client.post(url, data=body or {}, content_type="application/json", **headers)


def _slot(org, location, staff_user, *, starts_at):
    return AvailabilitySlot.objects.create(
        organization=org,
        location=location,
        staff=staff_user.staff,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(minutes=30),
        created_by=staff_user,
    )


def _appointment(patient, pregnancy, slot, *, by, status=Appointment.STATUS_BOOKED):
    return Appointment.objects.create(
        organization=slot.organization,
        patient=patient,
        pregnancy=pregnancy,
        slot=slot,
        location=slot.location,
        staff=slot.staff,
        appointment_type="anc_visit",
        starts_at=slot.starts_at,
        ends_at=slot.ends_at,
        status=status,
        booked_by=by,
    )


@pytest.fixture
def world(make_hospital, make_staff, auth):
    sender = make_hospital("Sender Hospital")
    receiver = make_hospital("Receiver Hospital")
    bystander = make_hospital("Bystander Hospital")
    provider = make_staff(sender.org, settings.ROLE_PROVIDER, "sprovider@sender.test")
    nurse = make_staff(sender.org, settings.ROLE_NURSE, "snurse@sender.test")
    care_manager = make_staff(sender.org, settings.ROLE_CARE_MANAGER, "scm@sender.test")
    r_provider = make_staff(receiver.org, settings.ROLE_PROVIDER, "rprovider@receiver.test")
    r_care_manager = make_staff(receiver.org, settings.ROLE_CARE_MANAGER, "rcm@receiver.test")

    patient = enrolled_mother(sender.org, "mother@sender.test")
    patient.refresh_from_db()
    patient.national_id = "3520212345671"
    patient.mrn = "SND-0001"
    patient.save(update_fields=["national_id", "mrn", "updated_at"])
    # The care manager works at her branch (location-scoped role).
    for clinician in (care_manager, provider, nurse):
        clinician.locations.add(patient.location)
    r_main = Location.objects.create(organization=receiver.org, name="Receiver Main", location_manager=receiver.admin)
    r_branch = Location.objects.create(
        organization=receiver.org, name="Receiver Maternity Wing", location_manager=receiver.admin
    )
    pregnancy = patient.current_pregnancy
    pregnancy.provider = provider.staff
    pregnancy.nurse = nurse.staff
    pregnancy.care_manager = care_manager.staff
    pregnancy.save(update_fields=["provider", "nurse", "care_manager", "updated_at"])

    # Clinical record at the sender.
    record_consent(
        purpose="document_storage", status="granted", recorded_by=sender.admin, recorded_via="staff", patient=patient
    )
    emergency_contacts.create_contact(patient, {"name": "Bilal Ahmed", "relation": "Husband", "phone": "03007654321"})
    band = Device.objects.create(organization=sender.org, serial_number=f"SND-{uuid.uuid4().hex[:6]}")
    band.assigned_pregnancy = pregnancy
    band.status = Device.STATUS_ASSIGNED
    band.assigned_at = timezone.now()
    band.save()
    reading = record_reading(pregnancy)
    DataBound.objects.create(
        organization=sender.org, patient=patient, metric="heart_rate", normal_min=60, normal_max=95
    )
    org_bound = DataBound.objects.create(organization=sender.org, metric="heart_rate", normal_min=55, normal_max=105)
    future = _appointment(
        patient,
        pregnancy,
        _slot(sender.org, patient.location, provider, starts_at=timezone.now() + timedelta(days=3)),
        by=sender.admin,
    )
    past = _appointment(
        patient,
        pregnancy,
        _slot(sender.org, patient.location, provider, starts_at=timezone.now() - timedelta(days=3)),
        by=sender.admin,
        status=Appointment.STATUS_COMPLETED,
    )
    document = MediaAsset.objects.create(
        organization=sender.org,
        location=patient.location,
        patient=patient,
        uploaded_by=sender.admin,
        category=MediaAsset.CATEGORY_LAB_REPORT,
        purpose=MediaAsset.PURPOSE_RECORD,
        file=ContentFile(b"\x89PNG fake", name="lab.png"),
        mime_type="image/png",
        size_bytes=9,
        sha256="0" * 64,
        attached_at=timezone.now(),
    )
    symptom = create_report(pregnancy, signs=[], note="Mild headache since morning.", by=patient.user)
    instruction = create_instruction(pregnancy, category="care_advice", text="Rest on your left side.", by=provider)

    return SimpleNamespace(
        sender=sender,
        receiver=receiver,
        bystander=bystander,
        provider=provider,
        nurse=nurse,
        care_manager=care_manager,
        r_provider=r_provider,
        r_care_manager=r_care_manager,
        r_main=r_main,
        r_branch=r_branch,
        patient=patient,
        pregnancy=pregnancy,
        band=band,
        reading=reading,
        org_bound=org_bound,
        future=future,
        past=past,
        document=document,
        symptom=symptom,
        instruction=instruction,
        sender_auth=auth(sender.admin.email),
        provider_auth=auth(provider.email),
        cm_auth=auth(care_manager.email),
        receiver_auth=auth(receiver.admin.email),
        r_cm_auth=auth(r_care_manager.email),
        r_provider_auth=auth(r_provider.email),
        bystander_auth=auth(bystander.admin.email),
        mother_auth=auth("mother@sender.test", MOTHER_PASSWORD),
    )


def request_body(world, **overrides) -> dict:
    return {
        "patient": str(world.patient.id),
        "to_organization": str(world.receiver.org.id),
        "reason": "higher_level_care",
        "note": "Severe pre-eclampsia features; needs a unit with NICU.",
        **overrides,
    }


@pytest.fixture
def requested(world, client):
    response = post(client, "/api/patient-transfers/", world.sender_auth, request_body(world))
    assert response.status_code == 201, response.content
    return response.json()


@pytest.fixture
def completed(world, client, requested):
    response = post(
        client,
        f"/api/patient-transfers/{requested['id']}/accept/",
        world.receiver_auth,
        {"location": str(world.r_branch.id), "mrn": "RCV-0042"},
    )
    assert response.status_code == 200, response.content
    return response.json()
