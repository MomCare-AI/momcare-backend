"""Review batch 61: the same movement entry sent again with another answer is
a conflict, never a silent "duplicate".

Failed before the fix: "as usual" stored, the response lost, the entry edited
to "no movements" and retried with the same client_id came back 200
"duplicate" with the stored "as usual" -- no danger sign, no alert.
"""

from __future__ import annotations

import pytest

from momcare_platform.modules.pregnancy.companion.models import FetalMovementLog
from momcare_platform.modules.pregnancy.companion.tests.test_phase19_companion import MOVEMENTS, movement, post
from momcare_platform.modules.pregnancy.delivery.tests.conftest import at_weeks

pytestmark = pytest.mark.django_db


def test_a_changed_answer_under_the_same_client_id_is_a_conflict(client, clinic):
    at_weeks(clinic.pregnancy, 30)
    body = movement("as_usual")
    assert post(client, MOVEMENTS, clinic.mother_auth, body).status_code == 201
    replay = post(client, MOVEMENTS, clinic.mother_auth, {**body, "pattern": "none"})
    assert replay.status_code == 409, replay.content
    assert replay.json()["code"] == "client_id_conflict"
    assert replay.json()["report_danger_sign"] == "/api/my-symptoms/"
    assert FetalMovementLog.objects.get().pattern == "as_usual"
    # The same answer again is still the stored row.
    again = post(client, MOVEMENTS, clinic.mother_auth, body)
    assert again.status_code == 200 and again.json()["sync_status"] == "duplicate"
