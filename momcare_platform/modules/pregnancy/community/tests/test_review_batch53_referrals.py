"""Review batch 53: a withdrawal re-sends her other referrals to the field app;
enrolment from a referral follows the inbox's branch reach."""

import json
from datetime import timedelta

import pytest
from django.conf import settings
from django.utils import timezone

from momcare_platform.conftest import DEFAULT_PASSWORD, with_onboarding_defaults
from momcare_platform.modules.pregnancy.community.models import CommunityReferral
from momcare_platform.modules.pregnancy.community.tests.conftest import login, post, register, sync
from momcare_platform.modules.pregnancy.community.tests.test_phase21_referrals import _referral_visit, _send

pytestmark = pytest.mark.django_db


def test_a_withdrawal_resends_her_acknowledged_referral_to_the_field_app(client, field):
    member_id, referral_id = _send(client, field)
    assert (
        post(client, f"/api/community-referrals/{referral_id}/acknowledge/", field.hospital_admin()).status_code == 200
    )
    # phone synced after this
    CommunityReferral.objects.filter(pk=referral_id).update(updated_at=timezone.now() - timedelta(hours=2))
    since = (timezone.now() - timedelta(hours=1)).isoformat()
    before = client.get(
        "/api/ngo/field/changes/", {"since": (timezone.now() - timedelta(hours=3)).isoformat()}, **field.worker_auth()
    ).json()
    assert any(r["member"]["name"] for r in before["referrals"])
    r = post(
        client,
        f"/api/ngo/community-members/{member_id}/consent/",
        field.coordinator_auth(),
        {"purpose": "community_outreach", "status": "withdrawn", "method": "verbal", "text_version": "2026-12-04"},
    )
    assert r.status_code in (200, 201), r.content
    changes = client.get("/api/ngo/field/changes/", {"since": since}, **field.worker_auth()).json()
    resent = {r["id"]: r for r in changes["referrals"]}
    assert referral_id in resent
    assert resent[referral_id]["member"]["deidentified"] is True
    assert "Shazia" not in json.dumps(resent[referral_id])


def test_staff_of_another_branch_cannot_enrol_from_the_referral(client, field, make_staff):
    from momcare_platform.core.locations.models import Location

    branch = Location.objects.create(organization=field.hospital.org, name="Gulberg Branch")
    other_branch = Location.objects.create(organization=field.hospital.org, name="Model Town")
    outsider = make_staff(field.hospital.org, settings.ROLE_CARE_MANAGER, "cm2@services.test")
    outsider.locations.add(other_branch)
    headers = field.worker_auth()
    member_id = register(client, headers)
    visit = _referral_visit(field, member_id)
    visit["referral"]["to_location"] = str(branch.pk)
    res = sync(client, headers, [visit]).json()["results"][0]
    referral_id = res["data"]["referral"]["id"]
    auth = login(client, outsider.email, DEFAULT_PASSWORD)
    assert client.get(f"/api/community-referrals/{referral_id}/", **auth).status_code == 404
    body = with_onboarding_defaults(
        {
            "first_name": "Shazia",
            "last_name": "Bibi",
            "address_line1": "House 1",
            "address_line2": "Street 2",
            "city": "Lahore",
            "state": "Punjab",
            "postal_code": "54000",
            "country": "Pakistan",
            "community_referral": referral_id,
        }
    )
    resp = client.post("/api/patients/", data=json.dumps(body), content_type="application/json", **auth)
    assert resp.status_code == 404
    assert CommunityReferral.objects.get(pk=referral_id).status != CommunityReferral.STATUS_ENROLLED
