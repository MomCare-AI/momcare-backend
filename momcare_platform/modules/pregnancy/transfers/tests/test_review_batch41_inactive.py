"""Review batch 41: a patient deactivated after the request is not accepted."""

from __future__ import annotations

import pytest

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.patients.models import Patient
from momcare_platform.modules.pregnancy.transfers.tests.conftest import post, request_body

pytestmark = pytest.mark.django_db


def test_accepting_a_patient_deactivated_since_the_request_is_refused(client, world):
    asked = post(client, "/api/patient-transfers/", world.sender_auth, request_body(world))
    assert asked.status_code == 201, asked.content
    with bypass_rls():
        Patient.objects.filter(pk=world.pregnancy.patient_id).update(is_active=False)

    done = post(
        client,
        f"/api/patient-transfers/{asked.json()['id']}/accept/",
        world.receiver_auth,
        {"location": str(world.r_branch.id), "mrn": "RCV-0042"},
    )
    assert done.status_code == 409, done.content
    assert done.json().get("code") == "inactive"
    with bypass_rls():
        assert Patient.objects.get(pk=world.pregnancy.patient_id).organization_id == world.sender.org.pk
