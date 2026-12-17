"""Review batch 45: the field app's changes feed and a retried batch.

- A task reassigned away from a worker stayed on their phone, with her name,
  for good (the feed only lists tasks assigned to the caller): ``tasks_removed``.
- A retried batch racing the first copy hit the unique index and failed whole.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import IntegrityError
from django.utils import timezone

from momcare_platform.core.common import sync
from momcare_platform.modules.pregnancy.bands.models import NgoTask
from momcare_platform.modules.pregnancy.community.models import CommunityMember
from momcare_platform.modules.pregnancy.community.tests.conftest import register

pytestmark = pytest.mark.django_db


def test_a_task_moved_to_another_worker_is_dropped_from_the_first_phone(client, field):
    member_id = register(client, field.worker_auth())
    task = NgoTask.objects.create(
        ngo=field.one.ngo,
        task_type=NgoTask.TYPE_DANGER_SIGN_FOLLOW_UP,
        community_member=CommunityMember.objects.get(pk=member_id),
        title="Follow her up",
        assigned_to=field.worker,
        due_at=timezone.now() + timedelta(days=1),
    )
    since = (timezone.now() - timedelta(minutes=5)).isoformat()
    first = client.get("/api/ngo/field/changes/", {"since": since}, **field.worker_auth()).json()
    assert str(task.pk) in [t["id"] for t in first["tasks"]]

    task.assigned_to = field.other_worker
    task.save(update_fields=["assigned_to", "updated_at"])
    after = client.get("/api/ngo/field/changes/", {"since": since}, **field.worker_auth()).json()
    assert str(task.pk) not in [t["id"] for t in after["tasks"]]
    assert str(task.pk) in after["tasks_removed"]
    # The new assignee is not told to drop it.
    theirs = client.get("/api/ngo/field/changes/", {"since": since}, **field.other_worker_auth()).json()
    assert str(task.pk) not in theirs["tasks_removed"]


def test_an_item_that_lost_the_race_to_its_first_copy_is_a_duplicate_not_a_failed_batch():
    """The handler's first run hits the unique index (the first copy committed
    after its lookup); run again, its lookup finds the stored row."""
    calls = []

    def handler(item):
        calls.append(item["client_id"])
        if len(calls) == 1:
            raise IntegrityError("duplicate key value violates unique constraint")
        return sync.ItemResult(item["client_id"], sync.DUPLICATE)

    results = sync.apply_batch([{"client_id": "a"}], handler)
    assert [r.status for r in results] == [sync.DUPLICATE]
    assert len(calls) == 2
