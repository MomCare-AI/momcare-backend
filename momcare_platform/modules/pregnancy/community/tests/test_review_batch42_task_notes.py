"""Review batch 42: a withdrawal clears the note of her FINISHED tasks too.

Failed before the fix: only her open tasks were cancelled (note "Consent
withdrawn"); a completed task kept the coordinator's free text about her
("called her on 0300..., moved to her mother's") in the portal and the field
app's changes feed.
"""

from __future__ import annotations

import pytest

from momcare_platform.modules.pregnancy.bands.models import NgoTask
from momcare_platform.modules.pregnancy.community.tests.conftest import post, register, sync, visit_item

pytestmark = pytest.mark.django_db
WITHDRAW = {"purpose": "community_outreach", "status": "withdrawn", "method": "verbal", "text_version": "2026-12-04"}
NOTE = "Called Shazia on 0300-1234567, she moved to her mother's in Chak 12"


def test_a_done_tasks_note_is_cleared_on_withdrawal(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    sync(client, headers, [visit_item(member_id, danger_signs=["vaginal_bleeding"], outcome="advice")])
    task = NgoTask.objects.get(community_member__pk=member_id)
    NgoTask.objects.filter(pk=task.pk).update(status=NgoTask.STATUS_DONE, resolution_note=NOTE)

    response = post(client, f"/api/ngo/community-members/{member_id}/consent/", field.coordinator_auth(), WITHDRAW)
    assert response.status_code in (200, 201), response.content

    task.refresh_from_db()
    assert task.status == NgoTask.STATUS_DONE
    assert task.resolution_note == ""
