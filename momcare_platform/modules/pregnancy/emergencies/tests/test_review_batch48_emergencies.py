"""Review batch 48: hospital-side emergencies.

* Her new SOS is not folded into an accepted case whose access has ended (the
  owner could no longer read where she is: the press reached nobody).
* A person's ETA is labelled as a person's, never as the routing provider's.
* With no responder covering her area she gets one message, not two.
* A hospital's request sees her open case keyed on her account (an SOS from
  before her enrolment), and answers ``case_already_open``.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import district, enrol, sindh
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.emergencies.models import EmergencyAccessGrant, EmergencyCase
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import post, sos
from momcare_platform.modules.pregnancy.emergencies.tests.test_emergencies import _accept, _ngo_url

pytestmark = pytest.mark.django_db


def test_a_new_sos_after_the_responders_access_ended_is_a_new_case(client, world):
    first = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    assert _accept(client, world, first).status_code == 200
    EmergencyAccessGrant.objects.filter(case_id=first).update(expires_at=timezone.now() - timedelta(minutes=1))
    second = sos(client, world.unenrolled_auth())
    assert second.status_code == 201, second.content
    assert second.json()["case"]["id"] != first and second.json()["case"]["status"] == "requested"
    old = EmergencyCase.objects.get(pk=first)
    assert old.status == EmergencyCase.STATUS_CANCELLED and old.cancelled_by_side == "system"
    # She is not told her emergency was cancelled: she just asked for help.
    assert not Notification.objects.filter(recipient=world.unenrolled, message__contains="was cancelled").exists()


def test_a_typed_eta_is_not_labelled_as_computed(client, world):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    _accept(client, world, case_id)
    EmergencyCase.objects.filter(pk=case_id).update(eta_provider="straight_line")
    assert post(client, _ngo_url(case_id, "eta"), world.ngo_one(), {"eta_minutes": 20}).status_code == 200
    assert EmergencyCase.objects.get(pk=case_id).eta_provider == ""


def test_with_no_responder_near_her_she_gets_one_message(client, world):
    karachi = district("Karachi", sindh())
    world.far.ngo.service_areas.update(is_active=False)
    case_id = sos(client, world.enrolled_auth(), admin1=sindh().pk, admin2=karachi.pk, country_code="PK").json()[
        "case"
    ]["id"]
    hers = Notification.objects.filter(recipient=world.enrolled_user, related_object_id=case_id)
    assert hers.count() == 1, list(hers.values_list("message", flat=True))
    assert "arrange transport" in hers.get().message


def test_a_hospital_request_sees_her_sos_from_before_enrolment(client, world):
    first = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    patient = enrol(world.unenrolled, world.hospital)
    world.provider.locations.add(patient.location)
    refused = client.post(
        "/api/emergencies/",
        data={"patient": str(patient.pk), "severity": "urgent", "consent_confirmed": True},
        content_type="application/json",
        **world.provider_auth(),
    )
    assert refused.status_code == 409, refused.content
    assert refused.json()["code"] == "case_already_open"
    assert EmergencyCase.objects.filter(patient_user=world.unenrolled).count() == 1
    assert first
