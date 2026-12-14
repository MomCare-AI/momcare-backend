"""Review batch 33: a withdrawal clears her name from task titles written before a rename.

Failed before the fix: titles were cleaned by replacing her CURRENT name, so a
"Follow up Shazia Bibi: ..." task written before the portal renamed her kept
the old name after she withdrew (the task list and the field app's changes
feed still showed it).
"""

from __future__ import annotations

import pytest

from momcare_platform.modules.pregnancy.bands.models import NgoTask
from momcare_platform.modules.pregnancy.community.tests.conftest import patch, post, register, sync, visit_item

pytestmark = pytest.mark.django_db
WITHDRAW = {"purpose": "community_outreach", "status": "withdrawn", "method": "verbal", "text_version": "2026-12-04"}


def test_a_title_with_her_earlier_name_is_cleared_too(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)  # "Shazia Bibi"
    sync(client, headers, [visit_item(member_id, danger_signs=["vaginal_bleeding"], outcome="advice")])
    task = NgoTask.objects.get(community_member__pk=member_id)
    assert task.title.startswith("Follow up Shazia Bibi: ")

    coordinator = field.coordinator_auth()
    copy = client.get(f"/api/ngo/community-members/{member_id}/", **coordinator).json()
    renamed = patch(
        client,
        f"/api/ngo/community-members/{member_id}/",
        coordinator,
        {"name": "Shazia Parveen", "base_updated_at": copy["updated_at"]},
    )
    assert renamed.status_code == 200, renamed.content
    response = post(client, f"/api/ngo/community-members/{member_id}/consent/", coordinator, WITHDRAW)
    assert response.status_code in (200, 201), response.content

    task.refresh_from_db()
    assert "Shazia" not in task.title and "Bibi" not in task.title and "Parveen" not in task.title
    assert task.title.startswith("Follow up a member: danger sign at a home visit")
