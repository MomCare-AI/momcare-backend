"""Review batch 66: emergencies.

* An SOS she pressed before enrolment joins the hospital that enrolled her: her
  next press raises the SOS alert there, and the hospital's own request is
  refused naming a case it can now open (adopted at enrolment).
* Suspending an NGO ends its access to the cases it owns, tells the hospital,
  and her next press is routed anew.
* An owner whose access has ended cannot dispatch or choose the destination.
* The 409 from a hospital's request names a case only if it is that hospital's.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.conf import settings
from django.utils import timezone

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.ngo import review
from momcare_platform.core.ngo.tests.fixtures import enrol
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.emergencies.models import EmergencyAccessGrant, EmergencyCase
from momcare_platform.modules.pregnancy.emergencies.services import adopt_open_case
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import post, sos
from momcare_platform.modules.pregnancy.emergencies.tests.test_emergencies import _accept, _ngo_url

pytestmark = pytest.mark.django_db


def _enrol_her(world):
    patient = enrol(world.unenrolled, world.hospital)
    world.provider.locations.add(patient.location)
    return patient


def test_her_next_press_brings_her_old_sos_to_her_new_hospital(client, world):
    first = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    patient = _enrol_her(world)
    again = sos(client, world.unenrolled_auth())
    assert again.status_code == 200, again.content
    case = EmergencyCase.objects.get(pk=first)
    assert case.organization_id == world.hospital.org.pk and case.patient_id == patient.pk
    assert Alert.objects.filter(pregnancy__patient=patient, source=Alert.SOURCE_SOS).exists()
    assert Notification.objects.filter(recipient=world.hospital.admin, related_object_id=case.pk).exists()


def test_enrolment_brings_her_sos_to_the_hospital(client, world):
    first = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    patient = _enrol_her(world)
    # The hook onboard_from_join_request calls (the fixture enrols without it).
    assert adopt_open_case(patient) is True
    refused = client.post(
        "/api/emergencies/",
        data={"patient": str(patient.pk), "severity": "urgent", "consent_confirmed": True},
        content_type="application/json",
        **world.provider_auth(),
    )
    assert refused.status_code == 409, refused.content
    assert refused.json()["case_id"] == first
    assert client.get(f"/api/emergencies/{first}/", **world.hospital_admin()).status_code == 200


def test_a_409_never_names_another_hospitals_case(client, world):
    first = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    EmergencyCase.objects.filter(pk=first).update(organization=world.other_hospital.org)
    patient = _enrol_her(world)
    refused = client.post(
        "/api/emergencies/",
        data={"patient": str(patient.pk), "severity": "urgent", "consent_confirmed": True},
        content_type="application/json",
        **world.provider_auth(),
    )
    assert refused.status_code == 409, refused.content
    assert refused.json().get("case_id") is None


def test_suspending_the_owner_releases_her_case(client, world):
    case_id = sos(client, world.enrolled_auth()).json()["case"]["id"]
    assert _accept(client, world, case_id).status_code == 200
    root = User.objects.create_user(
        email="root@b66.test",
        password=DEFAULT_PASSWORD,
        first_name="Root",
        last_name="Admin",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )
    review.decide(world.one.ngo, review.SUSPEND, by=root, note="Licence lapsed.")
    assert not EmergencyAccessGrant.objects.filter(case_id=case_id, revoked_at__isnull=True).exists()
    assert Notification.objects.filter(
        recipient=world.hospital.admin, related_object_id=case_id, message__contains="arrange transport"
    ).exists()
    again = sos(client, world.enrolled_auth())
    assert again.status_code == 201, again.content
    assert again.json()["case"]["id"] != case_id


def test_a_press_after_the_owner_was_suspended_is_routed_anew(client, world):
    case_id = sos(client, world.enrolled_auth()).json()["case"]["id"]
    assert _accept(client, world, case_id).status_code == 200
    type(world.one.ngo).objects.filter(pk=world.one.ngo.pk).update(status="suspended")
    again = sos(client, world.enrolled_auth())
    assert again.status_code == 201, again.content
    assert EmergencyCase.objects.get(pk=case_id).status == EmergencyCase.STATUS_CANCELLED


@pytest.mark.parametrize(
    ("action", "body"),
    [("destination", "hospital"), ("dispatch", "ambulance"), ("eta", {"eta_minutes": 10})],
)
def test_an_owner_whose_access_ended_cannot_move_the_case(client, world, action, body):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    assert _accept(client, world, case_id).status_code == 200
    headers = world.ngo_one()
    EmergencyAccessGrant.objects.filter(case_id=case_id).update(expires_at=timezone.now() - timedelta(minutes=1))
    if body == "hospital":
        body = {"organization": str(world.other_hospital.org.pk)}
    elif body == "ambulance":
        body = {"ambulance": str(world.ambulance.pk)}
    response = post(client, _ngo_url(case_id, action), headers, body)
    assert response.status_code == 409, response.content
    assert response.json()["code"] == "access_ended"
    assert EmergencyCase.objects.get(pk=case_id).organization_id is None
