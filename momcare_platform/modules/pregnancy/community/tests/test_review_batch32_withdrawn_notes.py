"""Review batch 32: after she withdraws, the NGO no longer reads its free text about her.

Failed before the fix: a referral the hospital had already received kept the
worker's note in the NGO's detail (beside a cleared name and a stripped
summary), and a hand-out's note stayed in the supplies ledger.
"""

from __future__ import annotations

import pytest

from momcare_platform.modules.pregnancy.community.tests.conftest import post, register
from momcare_platform.modules.pregnancy.community.tests.test_phase21_referrals import _send

pytestmark = pytest.mark.django_db
WITHDRAW = {"purpose": "community_outreach", "status": "withdrawn", "method": "verbal", "text_version": "2026-12-04"}


def _withdraw(client, field, member_id):
    response = post(client, f"/api/ngo/community-members/{member_id}/consent/", field.coordinator_auth(), WITHDRAW)
    assert response.status_code in (200, 201), response.content


def test_a_received_referrals_note_leaves_the_ngo_but_stays_with_the_hospital(client, field):
    member_id, referral_id = _send(client, field)
    assert (
        post(client, f"/api/community-referrals/{referral_id}/acknowledge/", field.hospital_admin()).status_code == 200
    )
    _withdraw(client, field, member_id)

    for url, headers in (
        (f"/api/ngo/referrals/{referral_id}/", field.coordinator_auth()),
        (f"/api/ngo/field/referrals/{referral_id}/", field.worker_auth()),
    ):
        body = client.get(url, **headers).json()
        assert body["member"]["deidentified"] is True and body["note"] == ""
    hospital = client.get(f"/api/community-referrals/{referral_id}/", **field.hospital_admin()).json()
    assert hospital["note"] == "Headache since morning"


def test_a_hand_out_note_leaves_the_ledger_with_her_name(client, field):
    headers = field.coordinator_auth()
    item = post(client, "/api/ngo/supplies/", headers, {"name": "IFA", "category": "ifa_tablets", "unit": "tablet"})
    item_id = item.json()["id"]
    post(client, f"/api/ngo/supplies/{item_id}/movements/", headers, {"kind": "receive", "quantity": 50})
    member_id = register(client, field.worker_auth())
    given = post(
        client,
        f"/api/ngo/supplies/{item_id}/movements/",
        headers,
        {"kind": "distribute", "quantity": 30, "member": member_id, "note": "Given to Shazia at home"},
    )
    assert given.status_code == 201, given.content
    _withdraw(client, field, member_id)

    rows = client.get(f"/api/ngo/supplies/{item_id}/movements/", **headers).json()["results"]
    handed = next(r for r in rows if r["kind"] == "distribute")
    assert handed["member"]["name"] == "(de-identified)" and handed["note"] == ""
