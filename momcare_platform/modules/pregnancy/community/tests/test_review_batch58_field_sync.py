"""Review batch 58: the field app's member edits and referrals.

- An edit already applied, retried after the month moved, came back "rejected"
  (it was validated before its replay was recognised).
- A referral of a woman reassigned to another worker stayed on the first
  worker's phone, with her name, even after she withdrew: ``referrals_removed``.
"""

from __future__ import annotations

from datetime import date, timedelta
from unittest import mock

import pytest
from django.utils import timezone

from momcare_platform.modules.pregnancy.community import services
from momcare_platform.modules.pregnancy.community.models import CommunityMember
from momcare_platform.modules.pregnancy.community.tests.conftest import ACK, cid, member_item, sync

pytestmark = pytest.mark.django_db

CHANGES = "/api/ngo/field/changes/"


def _shift(day, months):
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def test_an_applied_edit_retried_after_the_month_moved_is_a_duplicate(client, field):
    headers = field.worker_auth()
    created = sync(client, headers, [member_item()]).json()["results"][0]
    member = CommunityMember.objects.get(pk=created["id"])
    edit = {
        "type": "member",
        "client_id": cid(),
        "id": created["id"],
        "expected_delivery_month": _shift(timezone.localdate(), -3).strftime("%Y-%m"),
        "base_updated_at": member.updated_at.isoformat(),
    }
    assert sync(client, headers, [edit]).json()["results"][0]["status"] == "created"
    later = _shift(timezone.localdate(), 1)
    with mock.patch(
        "momcare_platform.modules.pregnancy.community.api.serializers.timezone.localdate", return_value=later
    ):
        again = sync(client, headers, [edit]).json()["results"][0]
    assert again["status"] == "duplicate", again


def test_a_referral_of_a_woman_moved_to_another_worker_is_dropped_from_the_first_phone(client, field):
    coordinator = field.coordinator_auth()
    created = sync(client, coordinator, [member_item(assigned_worker=str(field.worker.pk))]).json()["results"][0]
    member = CommunityMember.objects.get(pk=created["id"])
    member.assigned_worker = field.worker
    member.save()
    referral = sync(
        client,
        coordinator,
        [
            {
                "type": "referral",
                "client_id": cid(),
                "member": created["id"],
                "to_organization": str(field.hospital.org.pk),
                "urgency": "routine",
                "consent": ACK,
            }
        ],
    ).json()["results"][0]
    assert referral["status"] == "created", referral
    since = (timezone.now() - timedelta(minutes=10)).isoformat()
    first = client.get(CHANGES, {"since": since}, **field.worker_auth()).json()
    assert [r["id"] for r in first["referrals"]] == [referral["id"]]

    services.assign_member(member, field.other_worker)
    after = client.get(CHANGES, {"since": since}, **field.worker_auth()).json()
    assert after["referrals"] == [] and after["referrals_removed"] == [referral["id"]]
    theirs = client.get(CHANGES, {"since": since}, **field.other_worker_auth()).json()
    assert [r["id"] for r in theirs["referrals"]] == [referral["id"]] and theirs["referrals_removed"] == []
