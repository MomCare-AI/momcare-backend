"""Camp screening records (Phase 22, design N5): identity follows consent, the
platform safety net levels each screening, a person sends any referral, and
nothing becomes a hospital reading."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import punjab
from momcare_platform.modules.pregnancy.community.models import CommunityReferral, ScreeningResult
from momcare_platform.modules.pregnancy.community.tests.conftest import (
    ACK,
    cid,
    post,
    register,
    sync,
)
from momcare_platform.modules.pregnancy.outreach.models import HealthCamp

pytestmark = pytest.mark.django_db


@pytest.fixture
def camp(field):
    now = timezone.now()
    return HealthCamp.objects.create(
        ngo=field.one.ngo,
        title="Antenatal camp, Chak 12",
        starts_at=now - timedelta(hours=2),
        ends_at=now + timedelta(hours=4),
        admin1=punjab(),
        address="Government Girls School, Chak 12",
    )


def _url(camp, suffix=""):
    return f"/api/ngo/camps/{camp.pk}/screenings/{suffix}"


def _item(**values) -> dict:
    return {"client_id": cid(), "measured_at": (timezone.now() - timedelta(minutes=30)).isoformat(), **values}


def _screen(client, headers, camp, items):
    return post(client, _url(camp), headers, {"items": items})


def test_a_named_woman_and_a_walk_in_are_screened_and_levelled(client, field, camp):
    member_id = register(client, field.worker_auth())
    response = _screen(
        client,
        field.coordinator_auth(),
        camp,
        [
            _item(member=member_id, systolic_bp=165, diastolic_bp=112, hemoglobin="10.2"),
            _item(walk_in=True, systolic_bp=150, diastolic_bp=95),
            _item(walk_in=True, systolic_bp=118, diastolic_bp=76),
        ],
    )
    assert response.status_code == 200, response.content
    named, walk_in, normal = response.json()["results"]
    assert [r["status"] for r in (named, walk_in, normal)] == ["created"] * 3
    # High: "Refer today", the referral's fields prefilled -- never sent.
    assert named["data"]["level"] == "high" and named["data"]["suggested_referral"]["urgency"] == "urgent"
    prefill = named["data"]["referral_prefill"]
    assert prefill["member"] == member_id and prefill["screening"] == named["id"]
    assert not CommunityReferral.objects.exists()
    # A walk-in has no identity, so no referral can be sent for her: advice.
    assert walk_in["data"]["walk_in"] is True and walk_in["data"]["referral_prefill"] is None
    assert "register her first" in walk_in["data"]["advice"]
    assert normal["data"]["level"] == "low" and normal["data"]["suggested_referral"] is None
    stored = ScreeningResult.objects.get(pk=walk_in["id"])
    assert stored.member_id is None and stored.context == "camp" and stored.camp == camp

    listed = client.get(_url(camp), **field.coordinator_auth()).json()
    assert listed["count"] == 3
    assert {row["walk_in"] for row in listed["results"]} == {True, False}
    assert client.get(_url(camp) + "?walk_in=true", **field.coordinator_auth()).json()["count"] == 2


def test_nothing_from_a_camp_becomes_a_hospital_reading_or_alert(client, field, camp):
    from momcare_platform.modules.pregnancy.alerts.models import Alert  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.vitals.models import VitalReading  # noqa: PLC0415

    member_id = register(client, field.worker_auth())
    _screen(client, field.ngo_admin(), camp, [_item(member=member_id, systolic_bp=170, diastolic_bp=115)])
    assert VitalReading.objects.count() == 0 and Alert.objects.count() == 0


def test_the_referral_sent_on_a_camp_screening_counts_in_the_camp_report(client, field, camp):
    headers = field.coordinator_auth()
    member_id = register(client, field.worker_auth())
    screened = _screen(client, headers, camp, [_item(member=member_id, systolic_bp=165, diastolic_bp=112)])
    prefill = screened.json()["results"][0]["data"]["referral_prefill"]
    sent = post(
        client,
        "/api/ngo/referrals/",
        headers,
        {**prefill, "to_organization": str(field.hospital.org.pk), "consent": ACK},
    )
    assert sent.status_code == 201, sent.content
    referral = CommunityReferral.objects.get(pk=sent.json()["id"])
    assert str(referral.screening_id) == prefill["screening"] and referral.urgency == "urgent"
    summary = client.get(_url(camp, "summary/"), **headers).json()
    assert summary["referred"] == "<5" and summary["refer_today"] == "<5" and summary["enrolled"] == 0
    # The hospital reads the referral's summary, never the screening's id.
    hospital = client.get(f"/api/community-referrals/{referral.pk}/", **field.hospital_admin()).json()
    assert prefill["screening"] not in str(hospital)


def test_the_camp_figures_suppress_small_counts(client, field, camp):
    headers = field.ngo_admin()
    empty = client.get(_url(camp, "summary/"), **headers).json()
    assert empty["screened"] == 0 and empty["out_of_range"] == 0
    _screen(client, headers, camp, [_item(walk_in=True, systolic_bp=150, diastolic_bp=95) for _ in range(3)])
    three = client.get(_url(camp, "summary/"), **headers).json()
    assert three["screened"] == "<5" and three["walk_ins"] == "<5" and three["out_of_range"] == "<5"
    _screen(client, headers, camp, [_item(walk_in=True, systolic_bp=150, diastolic_bp=95) for _ in range(3)])
    six = client.get(_url(camp, "summary/"), **headers).json()
    assert six["screened"] == 6 and six["out_of_range"] == 6 and six["registered_women"] == 0
    # The NGO's report counts the period's camps' screening the same way.
    report = client.get("/api/ngo/reports/", **headers).json()
    assert report["camps"]["screening"]["screened"] == 6


def test_a_correction_replaces_the_screening_it_names(client, field, camp):
    headers = field.ngo_admin()
    first = _screen(client, headers, camp, [_item(walk_in=True, systolic_bp=190, diastolic_bp=60)]).json()
    wrong_id = first["results"][0]["id"]
    fixed = _screen(client, headers, camp, [_item(walk_in=True, systolic_bp=119, diastolic_bp=79, corrects=wrong_id)])
    assert fixed.json()["results"][0]["status"] == "created"
    summary = client.get(_url(camp, "summary/"), **headers).json()
    assert summary["screened"] == "<5" and summary["out_of_range"] == 0


def test_camp_screening_rules(client, field, camp):
    headers = field.coordinator_auth()
    member_id = register(client, field.worker_auth())
    late = _item(walk_in=True, systolic_bp=120, diastolic_bp=80)
    late["measured_at"] = (camp.starts_at - timedelta(hours=3)).isoformat()
    results = _screen(
        client,
        headers,
        camp,
        [
            late,
            _item(systolic_bp=120, diastolic_bp=80),  # neither a woman nor a walk-in
            _item(member=member_id, walk_in=True, systolic_bp=120, diastolic_bp=80),
            _item(walk_in=True),  # no measurement
            _item(walk_in=True, systolic_bp=120),  # half a BP
            _item(walk_in=True, systolic_bp=400, diastolic_bp=80),  # implausible
        ],
    ).json()["results"]
    assert [r["status"] for r in results] == ["rejected"] * 6
    assert results[0]["errors"]["code"] == "outside_camp"
    camp.status = HealthCamp.STATUS_CANCELLED
    camp.save(update_fields=["status"])
    cancelled = _screen(client, headers, camp, [_item(walk_in=True, systolic_bp=120, diastolic_bp=80)]).json()
    assert cancelled["results"][0]["errors"]["code"] == "camp_cancelled"
    assert not ScreeningResult.objects.exists()


def test_without_her_consent_she_is_screened_only_as_a_walk_in(client, field, camp):
    headers = field.ngo_admin()
    member_id = register(client, field.worker_auth())
    post(
        client,
        f"/api/ngo/community-members/{member_id}/consent/",
        headers,
        {"purpose": "community_outreach", "status": "withdrawn", "method": "verbal", "text_version": "2026-12-04"},
    )
    refused = _screen(client, headers, camp, [_item(member=member_id, systolic_bp=120, diastolic_bp=80)]).json()
    assert refused["results"][0]["status"] == "rejected"
    assert refused["results"][0]["errors"]["code"] == "consent_withdrawn"


def test_only_a_camp_screening_may_be_anonymous(field):
    with pytest.raises(IntegrityError), transaction.atomic():
        ScreeningResult.objects.create(
            ngo=field.one.ngo,
            member=None,
            context="home_visit",
            worker=field.worker,
            client_id=uuid.uuid4(),
            measured_at=timezone.now(),
            systolic_bp=120,
            diastolic_bp=80,
        )


def test_the_field_app_screens_at_a_camp_with_the_phase_21_rules(client, field, camp):
    headers = field.worker_auth()
    mine = register(client, headers)
    theirs = register(client, field.other_worker_auth())
    item = {"type": "camp_screening", "camp": str(camp.pk), **_item(member=mine, hemoglobin="6.5")}
    walk_in = {"type": "camp_screening", "camp": str(camp.pk), **_item(walk_in=True, hemoglobin="11.8")}
    other = {"type": "camp_screening", "camp": str(camp.pk), **_item(member=theirs, hemoglobin="12")}
    results = sync(client, headers, [item, walk_in, other]).json()["results"]
    assert [r["status"] for r in results] == ["created", "created", "rejected"]
    assert results[0]["data"]["level"] == "high"
    replay = sync(client, headers, [item]).json()["results"][0]
    assert replay["status"] == "duplicate" and replay["data"] == results[0]["data"]
    # Another NGO's camp is not one of yours.
    far_camp = HealthCamp.objects.create(
        ngo=field.two.ngo,
        title="Other camp",
        starts_at=camp.starts_at,
        ends_at=camp.ends_at,
        admin1=punjab(),
        address="x",
    )
    far = sync(client, headers, [{**walk_in, "client_id": cid(), "camp": str(far_camp.pk)}]).json()["results"][0]
    assert far["status"] == "rejected" and "camp" in far["errors"]


def test_tenancy_and_roles(client, field, camp):
    assert client.get(_url(camp), **field.ngo_two_admin()).status_code == 404
    assert client.get(_url(camp, "summary/"), **field.ngo_two_admin()).status_code == 404
    assert _screen(client, field.ngo_two_admin(), camp, [_item(walk_in=True, systolic_bp=1)]).status_code == 404
    for headers in (field.worker_auth(), field.hospital_admin(), field.mother_auth()):
        assert client.get(_url(camp), **headers).status_code == 403


def test_her_app_shows_what_was_measured_at_a_camp(client, field, camp):
    headers = field.worker_auth()
    member_id = register(client, headers)
    code = post(client, f"/api/ngo/field/members/{member_id}/link-code/", headers).json()["code"]
    post(client, "/api/my-community/link/", field.mother_auth(), {"code": code})
    _screen(client, field.ngo_admin(), camp, [_item(member=member_id, systolic_bp=128, diastolic_bp=84)])
    record = client.get("/api/my-community/", **field.mother_auth()).json()["results"][0]
    assert record["camp_screenings"][0]["camp"] == camp.title
    assert record["camp_screenings"][0]["measured_by"] == field.one.ngo.name


def test_the_list_query_count_is_fixed(client, field, camp):
    headers = field.ngo_admin()

    def count():
        with CaptureQueriesContext(connection) as captured:
            assert client.get(_url(camp), **headers).status_code == 200
        return len(captured)

    members = [register(client, field.worker_auth()) for _ in range(2)]
    _screen(client, headers, camp, [_item(member=m, systolic_bp=120, diastolic_bp=80) for m in members])
    two = count()
    more = [register(client, field.worker_auth()) for _ in range(4)]
    _screen(client, headers, camp, [_item(member=m, systolic_bp=165, diastolic_bp=112) for m in more])
    _screen(client, headers, camp, [_item(walk_in=True, systolic_bp=120, diastolic_bp=80) for _ in range(3)])
    assert count() == two
