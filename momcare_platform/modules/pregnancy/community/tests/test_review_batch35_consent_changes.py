"""Review batch 35: a consent change reaches the field app's changes feed.

Failed before the fix: the feed picks women by their row's updated_at, and
recording a consent wrote only the consent rows. A coordinator's home-location
grant (or a withdrawal that cleared nothing) never reached the worker's phone,
whose stale copy then refused or mis-sent her edits.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.modules.pregnancy.community.models import CommunityMember
from momcare_platform.modules.pregnancy.community.tests.conftest import post, register

pytestmark = pytest.mark.django_db


def test_a_portal_consent_grant_reaches_the_workers_changes_feed(client, field):
    member_id = register(client, field.worker_auth())
    # Her registration is long synced: the phone's last sync was after it.
    CommunityMember.objects.filter(pk=member_id).update(updated_at=timezone.now() - timedelta(hours=2))
    since = (timezone.now() - timedelta(hours=1)).isoformat()

    granted = post(
        client,
        f"/api/ngo/community-members/{member_id}/consent/",
        field.coordinator_auth(),
        {"purpose": "home_location", "status": "granted", "method": "verbal", "text_version": "2026-12-04"},
    )
    assert granted.status_code in (200, 201), granted.content

    changes = client.get("/api/ngo/field/changes/", {"since": since}, **field.worker_auth()).json()
    rows = {row["id"]: row for row in changes["members"]}
    assert member_id in rows
    assert rows[member_id]["consents"]["home_location"] == "granted"
