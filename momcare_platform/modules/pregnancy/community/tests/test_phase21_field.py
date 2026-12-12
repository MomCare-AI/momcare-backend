"""Phase 21 (N1): the field worker, the community register, home visits and the
offline sync -- through the API, on Postgres, nothing mocked."""

from __future__ import annotations

import gzip
import json
import uuid
from datetime import timedelta

from django.conf import settings
from django.core import mail
from django.urls import URLPattern, URLResolver, get_resolver
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import punjab
from momcare_platform.modules.pregnancy.bands.models import NgoTask
from momcare_platform.modules.pregnancy.community.models import (
    CommunityConsent,
    CommunityConsentEvent,
    CommunityMember,
    HomeVisit,
    ScreeningResult,
)
from momcare_platform.modules.pregnancy.community.tests.conftest import (
    CONSENT,
    cid,
    member_item,
    patch,
    post,
    put,
    register,
    sync,
    visit_item,
)

FIELD = "/api/ngo/field"


# ── The role ────────────────────────────────────────────────────────────────


def test_the_ngo_admin_invites_a_field_worker_whose_invitation_opens_the_app(client, field, settings):
    settings.MOMCARE_MOBILE_APP_LINK_BASE = "momcare://"
    response = post(
        client,
        "/api/ngo/members/",
        field.ngo_admin(),
        {"email": "Amna@LHT.test", "first_name": "Amna", "role": "ngo_field_worker"},
    )
    assert response.status_code == 201, response.content
    assert response.json()["role"] == "ngo_field_worker"
    invited = mail.outbox[-1]
    assert invited.to == ["amna@lht.test"]
    assert "MomCare field app" in invited.subject
    assert "momcare://reset-password?uid=" in invited.body
    # The web page stays underneath for a mail client that will not open the app.
    assert "/reset-password/ngo/" in invited.body
    # A coordinator cannot invite anybody.
    refused = post(
        client,
        "/api/ngo/members/",
        field.coordinator_auth(),
        {"email": "x@lht.test", "first_name": "X", "role": "ngo_field_worker"},
    )
    assert refused.status_code == 403


def test_a_field_worker_signs_in_to_the_field_app(client, field):
    response = client.post(
        "/api/auth/login/",
        data={"email": field.worker.email, "password": "NgoPass!2026"},
        content_type="application/json",
    )
    assert response.status_code == 200
    assert response.json()["user"]["portal"] == "ngo_field_app"
    me = client.get("/api/auth/me/", **field.worker_auth()).json()
    assert me["portal"] == "ngo_field_app"
    assert me["ngo_name"] == field.one.ngo.name


def _ngo_portal_routes() -> list[str]:
    """Every NGO portal route (``/api/ngo/...`` outside the field app),
    with sample ids in place of the patterns."""
    paths: list[str] = []

    def walk(patterns, prefix=""):
        for entry in patterns:
            if isinstance(entry, URLResolver):
                walk(entry.url_patterns, prefix + str(entry.pattern))
            elif isinstance(entry, URLPattern):
                raw = prefix + str(entry.pattern)
                paths.append(raw)

    walk(get_resolver().url_patterns)
    sample = "00000000-0000-4000-8000-000000000000"
    out = set()
    for raw in paths:
        if "api/v1" in raw or "ngo/" not in raw or "ngo/field" in raw or "platform-admin" in raw:
            continue
        path = raw.replace("^", "").replace("$", "").replace("/?", "/")
        path = path.replace("(?P<", "<")
        import re  # noqa: PLC0415

        path = re.sub(r"<[a-z_]+>\[0-9a-f-\]\{36\}\)", sample, path)
        path = re.sub(r"<[a-z_]+>[^)]*\)", sample, path)
        if not path.startswith("api/ngo/"):
            continue
        out.add("/" + path)
    return sorted(out)


def test_a_field_worker_reaches_no_ngo_portal_endpoint(client, field):
    routes = _ngo_portal_routes()
    assert "/api/ngo/members/" in routes and "/api/ngo/community-members/" in routes and len(routes) > 40
    headers = field.worker_auth()
    opened = []
    for path in routes:
        for method in ("get", "post", "patch", "delete"):
            response = getattr(client, method)(path, content_type="application/json", **headers)
            if response.status_code not in (403, 405):
                opened.append((method, path, response.status_code))
    assert opened == []


def test_the_field_app_is_for_ngo_people_only(client, field):
    assert client.get(f"{FIELD}/bootstrap/", **field.hospital_admin()).status_code == 403
    assert client.get(f"{FIELD}/bootstrap/", **field.mother_auth()).status_code == 403
    assert client.get(f"{FIELD}/bootstrap/").status_code == 401
    # Coordinators and admins may use the field app too.
    assert client.get(f"{FIELD}/bootstrap/", **field.coordinator_auth()).status_code == 200


# ── Registering a woman ─────────────────────────────────────────────────────


def test_a_woman_is_registered_only_with_her_consent(client, field):
    headers = field.worker_auth()
    no_consent = member_item()
    no_consent.pop("consent")
    response = sync(client, headers, [no_consent])
    assert response.status_code == 200
    result = response.json()["results"][0]
    assert result["status"] == "rejected"
    assert "consent" in result["errors"]

    withdrawn = member_item(consent={**CONSENT, "status": "withdrawn"})
    result = sync(client, headers, [withdrawn]).json()["results"][0]
    assert result["status"] == "rejected" and result["errors"]["code"] == "consent_required"

    bad_version = member_item(consent={**CONSENT, "text_version": "1999-01-01"})
    result = sync(client, headers, [bad_version]).json()["results"][0]
    assert result["status"] == "rejected" and result["errors"]["code"] == "unknown_text_version"
    assert CommunityMember.objects.count() == 0

    member_id = register(client, headers)
    member = CommunityMember.objects.get(pk=member_id)
    assert member.assigned_worker == field.worker and member.created_by == field.worker
    consent = CommunityConsent.objects.get(member=member)
    assert (consent.purpose, consent.status, consent.method, consent.recorded_via) == (
        "community_outreach",
        "granted",
        "verbal",
        "field_app",
    )
    assert CommunityConsentEvent.objects.filter(member=member).count() == 1


def test_her_home_location_is_kept_only_with_its_own_consent(client, field):
    headers = field.worker_auth()
    item = member_item(home_latitude="31.418700", home_longitude="73.079100")
    result = sync(client, headers, [item]).json()["results"][0]
    assert result["status"] == "rejected" and result["errors"]["code"] == "home_location_consent_required"
    item = member_item(
        home_latitude="31.418700", home_longitude="73.079100", consent={**CONSENT, "home_location": True}
    )
    result = sync(client, headers, [item]).json()["results"][0]
    assert result["status"] == "created"
    member = CommunityMember.objects.get(pk=result["id"])
    assert member.home_latitude is not None
    assert set(CommunityConsent.objects.filter(member=member).values_list("purpose", flat=True)) == {
        "community_outreach",
        "home_location",
    }
    # Withdrawing home_location clears the coordinates.
    sync(
        client,
        headers,
        [
            {
                "type": "consent",
                "client_id": cid(),
                "member": result["id"],
                "purpose": "home_location",
                "status": "withdrawn",
                "method": "verbal",
                "text_version": "2026-12-04",
            }
        ],
    )
    member.refresh_from_db()
    assert member.home_latitude is None and member.name == "Shazia Bibi"


def test_member_fields_are_validated(client, field):
    headers = field.worker_auth()
    rows = [
        member_item(name="Sh4zia"),
        member_item(phone="1111111"),
        member_item(age_years=70),
        member_item(expected_delivery_month="2031-01"),
        member_item(admin1=999999),
    ]
    results = sync(client, headers, rows).json()["results"]
    assert [r["status"] for r in results] == ["rejected"] * 5
    assert "name" in results[0]["errors"]
    assert "phone" in results[1]["errors"]
    assert "age_years" in results[2]["errors"]
    assert "expected_delivery_month" in results[3]["errors"]
    assert "admin1" in results[4]["errors"]


# ── Sync: idempotent, per-item, bounded ─────────────────────────────────────


def test_a_replayed_batch_creates_nothing(client, field):
    headers = field.worker_auth()
    member = member_item()
    visit = visit_item(
        member_client_id=member["client_id"], danger_signs=["swelling_face_hands_legs"], outcome="advice"
    )
    visit["screening"] = {"systolic_bp": 150, "diastolic_bp": 95, "hemoglobin": "10.2"}
    batch = [member, visit]
    first = sync(client, headers, batch).json()
    assert first["counts"] == {"created": 2, "duplicate": 0, "rejected": 0, "conflict": 0}
    counts = (CommunityMember.objects.count(), HomeVisit.objects.count(), ScreeningResult.objects.count())
    tasks = NgoTask.objects.count()
    second = sync(client, headers, batch).json()
    assert second["counts"] == {"created": 0, "duplicate": 2, "rejected": 0, "conflict": 0}
    assert [r["id"] for r in second["results"]] == [r["id"] for r in first["results"]]
    # The same advice for the duplicate as for the original.
    assert second["results"][1]["data"] == first["results"][1]["data"]
    assert (CommunityMember.objects.count(), HomeVisit.objects.count(), ScreeningResult.objects.count()) == counts
    assert NgoTask.objects.count() == tasks


def test_one_bad_item_is_rejected_and_the_rest_land(client, field):
    headers = field.worker_auth()
    member = member_item()
    bad = visit_item(member_client_id=member["client_id"], danger_signs=["not_a_sign"])
    good = visit_item(member_client_id=member["client_id"])
    results = sync(client, headers, [member, bad, good]).json()["results"]
    assert [r["status"] for r in results] == ["created", "rejected", "created"]
    assert results[1]["errors"]["code"] == "sign_not_for_phase"
    assert HomeVisit.objects.count() == 1


def test_batches_are_bounded_and_gzip_is_accepted(client, field):
    headers = field.worker_auth()
    too_many = [member_item() for _ in range(101)]
    assert sync(client, headers, too_many).status_code == 400
    assert sync(client, headers, []).status_code == 400
    twice = member_item()
    assert sync(client, headers, [twice, dict(twice)]).status_code == 400
    body = gzip.compress(json.dumps({"items": [member_item()]}).encode())
    response = client.post(
        f"{FIELD}/sync/", data=body, content_type="application/json", HTTP_CONTENT_ENCODING="gzip", **headers
    )
    assert response.status_code == 200 and response.json()["counts"]["created"] == 1
    # (``distribution`` was unknown here until Phase 22 added it.)
    unknown = sync(client, headers, [{"type": "teleport", "client_id": cid()}]).json()["results"][0]
    assert unknown["status"] == "rejected" and "type" in unknown["errors"]


def test_a_visit_older_than_thirty_days_or_in_the_future_is_refused(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    old = visit_item(member_id, visited_at=(timezone.now() - timedelta(days=31)).isoformat())
    future = visit_item(member_id, visited_at=(timezone.now() + timedelta(hours=1)).isoformat())
    naive = visit_item(member_id, visited_at="2026-12-01T10:00:00")
    results = sync(client, headers, [old, future, naive]).json()["results"]
    assert [r["status"] for r in results] == ["rejected"] * 3
    assert all("visited_at" in r["errors"] for r in results)


# ── Home visits ─────────────────────────────────────────────────────────────


def test_a_danger_sign_at_home_gives_go_now_advice_and_no_referral_opens_a_task(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    result = sync(client, headers, [visit_item(member_id, danger_signs=["vaginal_bleeding"], outcome="advice")]).json()
    data = result["results"][0]["data"]
    assert data["danger_severity"] == "emergency"
    assert data["advice"]["en"].startswith("Go to the hospital now")
    assert data["advice"]["ur"]
    task = NgoTask.objects.get(community_member__pk=member_id)
    assert task.task_type == NgoTask.TYPE_DANGER_SIGN_FOLLOW_UP and task.device_id is None
    # The coordinator works it in the portal's task list.
    tasks = client.get("/api/ngo/tasks/", **field.coordinator_auth()).json()["results"]
    row = next(t for t in tasks if t["id"] == str(task.pk))
    assert row["subject"] == "community_member" and row["band_id"] is None
    assert row["community_member"]["name"] == "Shazia Bibi"


def test_postnatal_visits_take_postnatal_and_newborn_signs_only(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    ok = visit_item(member_id, phase="postnatal", danger_signs=["heavy_bleeding_after_birth", "newborn_not_feeding"])
    wrong = visit_item(member_id, phase="postnatal", danger_signs=["leaking_fluid"])
    results = sync(client, headers, [ok, wrong]).json()["results"]
    assert results[0]["status"] == "created", results[0]
    assert results[1]["status"] == "rejected"


def test_a_home_screening_is_levelled_by_the_platform_safety_net(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    visit = visit_item(member_id)
    visit["screening"] = {"systolic_bp": 165, "diastolic_bp": 112, "heart_rate": 88}
    result = sync(client, headers, [visit]).json()["results"][0]
    screening = result["data"]["screening"]
    assert screening["level"] == "high"
    assert any(r["metric"] == "systolic_bp" and "ACOG" in r["source"] for r in screening["reasons"])
    assert screening["suggested_referral"] == {"urgency": "urgent", "text": "Refer today."}
    stored = ScreeningResult.objects.get(pk=screening["id"])
    assert stored.context == "home_visit" and stored.level == "high"
    # Implausible values are refused by VITAL_LIMITS, like any typed reading.
    bad = visit_item(member_id)
    bad["screening"] = {"systolic_bp": 400, "diastolic_bp": 90}
    result = sync(client, headers, [bad]).json()["results"][0]
    assert result["status"] == "rejected" and "screening" in result["errors"]


def test_a_check_in_far_from_her_registered_home_is_flagged_never_refused(client, field):
    headers = field.worker_auth()
    item = member_item(
        home_latitude="31.418700", home_longitude="73.079100", consent={**CONSENT, "home_location": True}
    )
    member_id = sync(client, headers, [item]).json()["results"][0]["id"]
    near = visit_item(member_id, checkin={"method": "gps", "latitude": "31.418900", "longitude": "73.079200"})
    far = visit_item(member_id, checkin={"method": "gps", "latitude": "31.450000", "longitude": "73.079100"})
    nothing = visit_item(member_id, checkin={"method": "gps"})
    results = sync(client, headers, [near, far, nothing]).json()["results"]
    assert results[0]["data"]["far_from_home"] is False
    assert results[1]["status"] == "created" and results[1]["data"]["far_from_home"] is True
    assert results[1]["data"]["distance_from_home_m"] > 3000
    assert results[2]["status"] == "rejected"


def _checklist(client, field) -> str:
    created = post(
        client,
        "/api/ngo/visit-checklists/",
        field.ngo_admin(),
        {
            "name": "Antenatal home visit",
            "phase": "antenatal",
            "items": [
                {
                    "code": "ifa_tablets",
                    "label": "Taking iron-folic acid tablets?",
                    "type": "yes_no",
                    "required": True,
                },
                {"code": "meals", "label": "Meals yesterday", "type": "number", "min": 0, "max": 10},
                {
                    "code": "facility",
                    "label": "Where will she deliver?",
                    "type": "choice",
                    "choices": ["Home", "Facility"],
                },
            ],
        },
    )
    assert created.status_code == 201, created.content
    return created.json()["id"]


def test_checklists_are_written_by_the_admin_frozen_once_published_and_answers_checked(client, field):
    checklist_id = _checklist(client, field)
    # A coordinator reads but does not write.
    assert client.get("/api/ngo/visit-checklists/", **field.coordinator_auth()).json()["count"] == 1
    assert patch(client, f"/api/ngo/visit-checklists/{checklist_id}/", field.coordinator_auth(), {}).status_code == 403
    headers = field.worker_auth()
    member_id = register(client, headers)
    # A draft is not usable in the field.
    draft = sync(client, headers, [visit_item(member_id, checklist=checklist_id, answers={"ifa_tablets": True})])
    assert draft.json()["results"][0]["status"] == "rejected"
    assert post(client, f"/api/ngo/visit-checklists/{checklist_id}/publish/", field.ngo_admin()).status_code == 200
    edit = patch(client, f"/api/ngo/visit-checklists/{checklist_id}/", field.ngo_admin(), {"description": "x"})
    assert edit.status_code == 409
    bootstrap = client.get(f"{FIELD}/bootstrap/", **headers).json()
    assert [c["id"] for c in bootstrap["checklists"]] == [checklist_id]
    rows = [
        visit_item(member_id, checklist=checklist_id, answers={"ifa_tablets": True, "meals": 3, "facility": "Home"}),
        visit_item(member_id, checklist=checklist_id, answers={"meals": 3}),
        visit_item(member_id, checklist=checklist_id, answers={"ifa_tablets": "yes"}),
        visit_item(member_id, checklist=checklist_id, answers={"ifa_tablets": True, "meals": 12}),
        visit_item(member_id, checklist=checklist_id, answers={"ifa_tablets": True, "surprise": 1}),
    ]
    assert [r["status"] for r in sync(client, headers, rows).json()["results"]] == [
        "created",
        "rejected",
        "rejected",
        "rejected",
        "rejected",
    ]
    # A new version: the next number, a draft, the old one stays published until it is.
    again = post(
        client,
        "/api/ngo/visit-checklists/",
        field.ngo_admin(),
        {"name": "Antenatal home visit", "items": [{"code": "ifa_tablets", "label": "IFA?", "type": "yes_no"}]},
    )
    assert again.status_code == 201 and again.json()["version"] == 2
    bad = post(client, "/api/ngo/visit-checklists/", field.ngo_admin(), {"name": "Bad", "items": [{"code": "X"}]})
    assert bad.status_code == 400


def test_visits_are_immutable_and_a_correction_names_the_visit_it_corrects(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    original = visit_item(member_id, notes="BP cuff broken")
    original["screening"] = {"hemoglobin": "10.9"}
    first = sync(client, headers, [original]).json()["results"][0]["id"]
    correction = sync(client, headers, [visit_item(member_id, corrects=first, notes="Cuff replaced")]).json()
    assert correction["results"][0]["status"] == "created"
    assert HomeVisit.objects.get(pk=correction["results"][0]["id"]).corrects_id is not None
    from django.db import connection, transaction  # noqa: PLC0415
    from django.db.utils import InternalError, ProgrammingError  # noqa: PLC0415

    for statement in (
        "UPDATE community_homevisit SET notes = 'rewritten'",
        "DELETE FROM community_homevisit",
        "UPDATE community_screeningresult SET level = 'low'",
        "UPDATE community_communityconsentevent SET status = 'granted'",
    ):
        refused = False
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(statement)
        except InternalError, ProgrammingError:
            refused = True
        except Exception as exc:  # noqa: BLE001 - the trigger's SQLSTATE maps to one of a few classes
            refused = "immutable" in str(exc) or "append-only" in str(exc) or "never" in str(exc)
        assert refused, statement


# ── Editing, conflicts, withdrawal ──────────────────────────────────────────


def test_a_stale_edit_is_a_conflict_with_the_server_copy(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    copy = client.get(f"/api/ngo/community-members/{member_id}/", **field.coordinator_auth()).json()
    # The coordinator edits in the portal first.
    edited = patch(
        client,
        f"/api/ngo/community-members/{member_id}/",
        field.coordinator_auth(),
        {"village": "Chak 12", "base_updated_at": copy["updated_at"]},
    )
    assert edited.status_code == 200, edited.content
    # The worker's offline edit was made on the older copy.
    item = {
        "type": "member",
        "client_id": cid(),
        "id": member_id,
        "age_years": 25,
        "base_updated_at": copy["updated_at"],
    }
    result = sync(client, headers, [item]).json()["results"][0]
    assert result["status"] == "conflict"
    assert result["server"]["area"]["village"] == "Chak 12"
    fresh = sync(
        client,
        headers,
        [{**item, "client_id": cid(), "base_updated_at": result["server"]["updated_at"]}],
    ).json()["results"][0]
    assert fresh["status"] == "created"
    replay = sync(client, headers, [{**item, "client_id": item["client_id"]}]).json()["results"][0]
    assert replay["status"] == "conflict"  # never applied: still stale
    assert CommunityMember.objects.get(pk=member_id).age_years == 25
    # The portal too answers 409 for a stale copy.
    stale = patch(
        client,
        f"/api/ngo/community-members/{member_id}/",
        field.coordinator_auth(),
        {"village": "Chak 14", "base_updated_at": copy["updated_at"]},
    )
    assert stale.status_code == 409 and stale.json()["code"] == "conflict"


def test_withdrawing_consent_de_identifies_her_and_keeps_the_counts(client, field):
    headers = field.worker_auth()
    item = member_item(
        home_latitude="31.418700", home_longitude="73.079100", consent={**CONSENT, "home_location": True}
    )
    member_id = sync(client, headers, [item]).json()["results"][0]["id"]
    visit = visit_item(
        member_id,
        notes="Lives behind the mosque",
        checkin={"method": "gps", "latitude": "31.418900", "longitude": "73.079200"},
        danger_signs=["swelling_face_hands_legs"],
    )
    visit["screening"] = {"systolic_bp": 120, "diastolic_bp": 80}
    sync(client, headers, [visit])
    response = post(
        client,
        f"/api/ngo/community-members/{member_id}/consent/",
        field.coordinator_auth(),
        {"purpose": "community_outreach", "status": "withdrawn", "method": "verbal", "text_version": "2026-12-04"},
    )
    assert response.status_code == 200, response.content
    member = CommunityMember.objects.get(pk=member_id)
    assert (member.name, member.phone, member.village, member.home_latitude) == ("", "", "", None)
    assert member.status == "withdrawn" and member.deidentified_at is not None
    assert member.admin1_id == punjab().pk  # the area stays, for programme counts
    stored = HomeVisit.objects.get(member=member)
    assert (stored.notes, stored.checkin_latitude, stored.deidentified_at is not None) == ("", None, True)
    assert stored.danger_signs == ["swelling_face_hands_legs"]  # the sign stays (no identity in it)
    assert ScreeningResult.objects.filter(member=member).count() == 1
    assert not NgoTask.objects.filter(community_member=member, status__in=NgoTask.OPEN_STATUSES).exists()
    # Nothing more can be recorded for her, and she cannot be re-identified.
    result = sync(client, headers, [visit_item(member_id)]).json()["results"][0]
    assert result["status"] == "rejected" and result["errors"]["code"] == "consent_withdrawn"
    again = post(
        client,
        f"/api/ngo/community-members/{member_id}/consent/",
        field.coordinator_auth(),
        {"purpose": "community_outreach", "status": "granted", "method": "verbal", "text_version": "2026-12-04"},
    )
    assert again.status_code == 409


# ── Scoping ─────────────────────────────────────────────────────────────────


def test_a_field_worker_works_their_own_women_and_another_ngo_is_a_404(client, field):
    mine = register(client, field.worker_auth())
    theirs = register(client, field.other_worker_auth(), name="Nusrat Bibi")
    far = register(client, field.far_worker_auth(), name="Far Bibi")
    bootstrap = client.get(f"{FIELD}/bootstrap/", **field.worker_auth()).json()
    assert [m["id"] for m in bootstrap["members"]] == [mine]
    # Another worker's woman (same NGO) and another NGO's woman are not found.
    for other in (theirs, far):
        result = sync(client, field.worker_auth(), [visit_item(other)]).json()["results"][0]
        assert result["status"] == "rejected" and "member" in result["errors"]
        assert post(client, f"{FIELD}/members/{other}/link-code/", field.worker_auth()).status_code == 404
    # A coordinator works any woman of their NGO, never another NGO's.
    assert sync(client, field.coordinator_auth(), [visit_item(theirs)]).json()["results"][0]["status"] == "created"
    assert sync(client, field.coordinator_auth(), [visit_item(far)]).json()["results"][0]["status"] == "rejected"
    assert client.get(f"/api/ngo/community-members/{far}/", **field.ngo_admin()).status_code == 404
    assert client.get(f"/api/ngo/community-members/{mine}/", **field.ngo_two_admin()).status_code == 404
    listing = client.get("/api/ngo/community-members/", **field.ngo_admin()).json()
    assert {m["id"] for m in listing["results"]} == {mine, theirs}
    visits = client.get("/api/ngo/home-visits/", **field.ngo_two_admin()).json()
    assert visits["count"] == 0


def test_a_hospital_reads_none_of_the_ngo_register(client, field):
    register(client, field.worker_auth())
    assert client.get("/api/ngo/community-members/", **field.hospital_admin()).status_code == 403
    from django.db import connection  # noqa: PLC0415

    from momcare_platform.modules.pregnancy.emergencies.tests.conftest import count_as, probe_role  # noqa: PLC0415

    with connection.cursor() as cursor:
        role = probe_role(cursor)
        for table in ("community_communitymember", "community_homevisit", "community_communityconsent"):
            assert count_as(cursor, role, table, org=field.hospital.org.pk) == 0
            assert count_as(cursor, role, table, ngo=field.two.ngo.pk) == 0
            assert count_as(cursor, role, table) == 0
        assert count_as(cursor, role, "community_communitymember", ngo=field.one.ngo.pk) == 1


def test_assigning_a_woman_moves_her_to_the_new_workers_app(client, field):
    member_id = register(client, field.worker_auth())
    since = client.get(f"{FIELD}/bootstrap/", **field.worker_auth()).json()["server_time"]
    response = post(
        client,
        f"/api/ngo/community-members/{member_id}/assign/",
        field.coordinator_auth(),
        {"worker": str(field.other_worker.pk)},
    )
    assert response.status_code == 200
    assert response.json()["assigned_worker"]["id"] == str(field.other_worker.pk)
    changes = client.get(f"{FIELD}/changes/", {"since": since}, **field.other_worker_auth()).json()
    assert [m["id"] for m in changes["members"]] == [member_id]
    # Another NGO's person cannot be assigned.
    refused = post(
        client,
        f"/api/ngo/community-members/{member_id}/assign/",
        field.coordinator_auth(),
        {"worker": str(field.far_worker.pk)},
    )
    assert refused.status_code == 400
    assert client.get(f"{FIELD}/changes/", **field.worker_auth()).status_code == 400


# ── Her app ─────────────────────────────────────────────────────────────────


def test_she_links_her_app_with_the_workers_code_and_sees_what_the_ngo_holds(client, field, settings):
    headers = field.worker_auth()
    member_id = register(client, headers)
    visit = visit_item(member_id, danger_signs=["swelling_face_hands_legs"], outcome="advice")
    visit["screening"] = {"systolic_bp": 128, "diastolic_bp": 84}
    sync(client, headers, [visit])
    assert client.get("/api/my-community/", **field.mother_auth()).json()["count"] == 0
    code = post(client, f"{FIELD}/members/{member_id}/link-code/", headers).json()["code"]
    assert len(code) == 6 and code.isdigit()
    member = CommunityMember.objects.get(pk=member_id)
    assert code not in member.link_code_hash  # only the HMAC is stored
    wrong = post(
        client, "/api/my-community/link/", field.mother_auth(), {"code": "000000" if code != "000000" else "111111"}
    )
    assert wrong.status_code == 400
    linked = post(client, "/api/my-community/link/", field.mother_auth(), {"code": code})
    assert linked.status_code == 201, linked.content
    body = linked.json()
    assert body["ngo"]["name"] == field.one.ngo.name
    assert body["visits"][0]["danger_signs"] == ["Swelling of fingers, face or legs"]
    assert body["visits"][0]["measurements"][0]["measured_by"] == field.one.ngo.name
    # The code is spent.
    assert post(client, "/api/my-community/link/", field.mother_auth(), {"code": code}).status_code == 400
    # The NGO sees that she is linked, never which account.
    portal = client.get(f"/api/ngo/community-members/{member_id}/", **field.ngo_admin()).json()
    assert portal["app_linked"] is True
    assert field.mother.email not in json.dumps(portal) and str(field.mother.pk) not in json.dumps(portal)
    # Her data export carries it.
    from momcare_platform.modules.pregnancy.privacy.data_export import build_sections  # noqa: PLC0415

    sections: dict = dict(build_sections(field.mother))
    assert sections["community_records"][0]["ngo"]["name"] == field.one.ngo.name


def test_an_expired_code_does_not_link(client, field):
    member_id = register(client, field.worker_auth())
    code = post(client, f"{FIELD}/members/{member_id}/link-code/", field.worker_auth()).json()["code"]
    CommunityMember.objects.filter(pk=member_id).update(link_code_expires_at=timezone.now() - timedelta(seconds=1))
    assert post(client, "/api/my-community/link/", field.mother_auth(), {"code": code}).status_code == 400


def test_she_withdraws_her_ngo_consent_herself(client, field):
    member_id = register(client, field.worker_auth())
    code = post(client, f"{FIELD}/members/{member_id}/link-code/", field.worker_auth()).json()["code"]
    post(client, "/api/my-community/link/", field.mother_auth(), {"code": code})
    # Another woman cannot touch her record.
    other = put(
        client,
        f"/api/my-community/{member_id}/consent/",
        field.worker_auth(),
        {"purpose": "community_outreach", "status": "withdrawn", "text_version": "2026-12-04"},
    )
    assert other.status_code == 403
    response = put(
        client,
        f"/api/my-community/{member_id}/consent/",
        field.mother_auth(),
        {"purpose": "community_outreach", "status": "withdrawn", "text_version": "2026-12-04"},
    )
    assert response.status_code == 200 and response.json()["unlinked"] is True
    member = CommunityMember.objects.get(pk=member_id)
    assert member.name == "" and member.user_id is None
    event = CommunityConsentEvent.objects.filter(member=member).latest("created_at")
    assert (event.method, event.recorded_via, event.recorded_by_id) == ("app", "her_app", field.mother.pk)
    assert client.get("/api/my-community/", **field.mother_auth()).json()["count"] == 0


def test_closing_her_account_unlinks_her_ngo_records(client, field):
    from momcare_platform.modules.pregnancy.privacy import closure  # noqa: PLC0415

    member_id = register(client, field.worker_auth())
    code = post(client, f"{FIELD}/members/{member_id}/link-code/", field.worker_auth()).json()["code"]
    post(client, "/api/my-community/link/", field.mother_auth(), {"code": code})
    request = closure.request_closure(field.mother)
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    root = User.objects.create_superuser(email="root@momcare.test", password="RootPass!2026")
    done = closure.complete_closure(request.pk, by=root)
    assert done.summary["community_records_unlinked"] == 1
    member = CommunityMember.objects.get(pk=member_id)
    assert member.user_id is None and member.name == "Shazia Bibi"


# ── Bootstrap and changes ───────────────────────────────────────────────────


def test_bootstrap_carries_what_the_app_needs_offline(client, field):
    register(client, field.worker_auth())
    body = client.get(f"{FIELD}/bootstrap/", **field.worker_auth()).json()
    assert body["me"]["role"] == settings.ROLE_NGO_FIELD_WORKER
    assert {"antenatal", "postnatal", "newborn"} <= set(body["danger_signs"])
    assert body["members"][0]["consents"]["community_outreach"] == "granted"
    assert (
        body["safety_thresholds"]["metrics"] if "metrics" in body["safety_thresholds"] else body["safety_thresholds"]
    )
    assert len(body["versions"]["danger_signs"]) == 12
    assert body["consent_text_versions"]["community_outreach"] == "2026-12-04"
    assert [h["name"] for h in body["hospitals"]] == ["Mayo Clinic", "Services Hospital"]
    assert body["limits"]["max_items_per_batch"] == 100


def test_a_code_refused_as_already_linked_is_still_spent(client, field):
    """The 409 was raised inside the transaction that spent the code, so the
    spend rolled back and the code stayed live for its full 15 minutes."""
    first = register(client, field.worker_auth())
    second = register(client, field.worker_auth(), first_name="Rubina")
    code = post(client, f"{FIELD}/members/{first}/link-code/", field.worker_auth()).json()["code"]
    assert post(client, "/api/my-community/link/", field.mother_auth(), {"code": code}).status_code == 201
    code = post(client, f"{FIELD}/members/{second}/link-code/", field.worker_auth()).json()["code"]

    refused = post(client, "/api/my-community/link/", field.mother_auth(), {"code": code})

    assert refused.status_code == 409 and refused.json()["code"] == "already_linked"
    assert CommunityMember.objects.get(pk=second).link_code_hash == ""
    assert post(client, "/api/my-community/link/", field.mother_auth(), {"code": code}).status_code == 400


# ── Review of the field app (11 Dec) ───────────────────────────────────────


def test_malformed_input_is_refused_never_a_500_for_the_whole_batch(client, field):
    """Each of these answered 500: ATOMIC_REQUESTS rolled the whole batch back
    and the app resent it forever."""
    headers = field.worker_auth()
    member = member_item()
    impossible = visit_item(member_client_id=member["client_id"], visited_at="2026-02-30T10:00:00+05:00")
    results = sync(client, headers, [member, impossible]).json()["results"]
    assert [r["status"] for r in results] == ["created", "rejected"]
    assert "visited_at" in results[1]["errors"]

    surrogate = '{"items": [{"type": "member", "client_id": "' + cid() + '", "name": "\\ud800"}]}'
    response = client.post(f"{FIELD}/sync/", data=surrogate, content_type="application/json", **headers)
    assert response.status_code == 400
    deep = client.post(f"{FIELD}/sync/", data="[" * 100_000, content_type="application/json", **headers)
    assert deep.status_code == 400
    assert client.get(f"{FIELD}/changes/?since=2026-02-30T00:00:00Z", **headers).status_code == 400


def test_a_number_answer_too_large_for_a_float_is_refused():
    from momcare_platform.modules.pregnancy.community import services  # noqa: PLC0415

    assert services._finite(3.5) and not services._finite(10**400)


def test_a_replay_answers_its_stored_row_before_any_check(client, field):
    """A lost answer retried after midnight was refused (the expected month
    had moved), so the worker registered her again."""
    headers = field.worker_auth()
    item = member_item()
    first = sync(client, headers, [item]).json()["results"][0]
    stale = {**item, "expected_delivery_month": "2000-01"}  # would fail validation today

    replay = sync(client, headers, [stale]).json()["results"][0]

    assert replay["status"] == "duplicate" and replay["id"] == first["id"]
    consent = {
        "type": "consent",
        "client_id": cid(),
        "member": first["id"],
        "purpose": "home_location",
        "status": "granted",
        "method": "verbal",
        "text_version": "2026-12-04",
    }
    assert sync(client, headers, [consent]).json()["results"][0]["status"] == "created"
    again = sync(client, headers, [{**consent, "member": cid()}]).json()["results"][0]
    assert again["status"] == "duplicate"


def test_a_grant_recorded_offline_before_her_withdrawal_does_not_bring_consent_back(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    body = {"purpose": "home_location", "method": "verbal", "text_version": "2026-12-04"}
    withdrawn = post(
        client,
        f"/api/ngo/community-members/{member_id}/consent/",
        field.coordinator_auth(),
        {**body, "status": "withdrawn"},
    )
    assert withdrawn.status_code == 200, withdrawn.content
    late = {
        "type": "consent",
        "client_id": cid(),
        "member": member_id,
        "status": "granted",
        "recorded_at": (timezone.now() - timedelta(days=2)).isoformat(),
        **body,
    }

    assert sync(client, headers, [late]).json()["results"][0]["status"] == "created"  # kept as history

    assert CommunityConsent.objects.get(member_id=uuid.UUID(member_id), purpose="home_location").status == "withdrawn"
    assert (
        CommunityConsentEvent.objects.filter(member_id=uuid.UUID(member_id), purpose="home_location").count() == 2
    )  # her withdrawal + the late grant


def test_de_identification_clears_her_name_from_tasks_and_her_text_answers(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers, name="Rukhsana Parveen")
    checklist = post(
        client,
        "/api/ngo/visit-checklists/",
        field.ngo_admin(),
        {
            "name": "Home visit",
            "phase": "antenatal",
            "items": [
                {"code": "ifa", "label": "IFA?", "type": "yes_no"},
                {"code": "remarks", "label": "Remarks", "type": "text"},
            ],
        },
    ).json()["id"]
    assert post(client, f"/api/ngo/visit-checklists/{checklist}/publish/", field.ngo_admin()).status_code == 200
    visit = visit_item(
        member_id,
        danger_signs=["swelling_face_hands_legs"],
        checklist=checklist,
        answers={"ifa": True, "remarks": "Husband works in Dubai"},
    )
    assert sync(client, headers, [visit]).json()["results"][0]["status"] == "created"
    assert "Rukhsana" in NgoTask.objects.get(community_member_id=uuid.UUID(member_id)).title

    response = post(
        client,
        f"/api/ngo/community-members/{member_id}/consent/",
        field.coordinator_auth(),
        {"purpose": "community_outreach", "status": "withdrawn", "method": "verbal", "text_version": "2026-12-04"},
    )

    assert response.status_code == 200, response.content
    assert "Rukhsana" not in NgoTask.objects.get(community_member_id=uuid.UUID(member_id)).title
    assert HomeVisit.objects.get(member_id=uuid.UUID(member_id)).answers == {"ifa": True, "remarks": ""}


def test_a_check_in_with_seven_decimals_is_rounded_not_refused(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    visit = visit_item(member_id, checkin={"method": "gps", "latitude": 31.5203701, "longitude": 74.3587149})

    result = sync(client, headers, [visit]).json()["results"][0]

    assert result["status"] == "created", result
    assert str(HomeVisit.objects.get().checkin_latitude) == "31.520370"


def test_the_next_since_reaches_back_past_rows_still_committing(client, field):
    headers = field.worker_auth()
    before = timezone.now()
    body = client.get(f"{FIELD}/bootstrap/", **headers).json()
    from django.utils.dateparse import parse_datetime  # noqa: PLC0415

    server_time = parse_datetime(body["server_time"])
    assert server_time is not None and server_time <= before - timedelta(minutes=1)


def test_an_expected_month_with_a_huge_or_non_ascii_year_is_a_rejected_item(client, field):
    """A 12-digit year overflowed date(): the whole batch answered 500 and the
    worker's offline queue stuck behind it (12 Dec 2026)."""
    rows = [member_item(expected_delivery_month="99999999999-01"), member_item(expected_delivery_month="２٠٢٧-01")]
    response = sync(client, field.worker_auth(), rows)
    assert response.status_code == 200, response.content
    results = response.json()["results"]
    assert [r["status"] for r in results] == ["rejected", "rejected"]
    assert all("expected_delivery_month" in r["errors"] for r in results)


def test_a_code_shown_before_she_withdrew_never_links_her_app(client, field):
    """The code was spent after her withdrawal de-identified the record (a
    race: the withdrawal clears the code too): it is spent and links nothing."""
    from django.utils import timezone  # noqa: PLC0415

    headers = field.worker_auth()
    member_id = register(client, headers)
    code = post(client, f"{FIELD}/members/{member_id}/link-code/", headers).json()["code"]
    CommunityMember.objects.filter(pk=member_id).update(deidentified_at=timezone.now())

    response = post(client, "/api/my-community/link/", field.mother_auth(), {"code": code})

    assert response.status_code == 400, response.content
    member = CommunityMember.objects.get(pk=member_id)
    assert member.user_id is None and member.link_code_hash == ""


def test_her_home_location_takes_the_field_phones_raw_gps_fix(client, field):
    """The field app sends the phone's fix with 7+ decimals; the 6-place
    DecimalField refused the whole member item (12 Dec 2026)."""
    item = member_item(
        home_latitude=31.418712345, home_longitude=73.079198765, consent={**CONSENT, "home_location": True}
    )
    result = sync(client, field.worker_auth(), [item]).json()["results"][0]
    assert result["status"] == "created", result
    member = CommunityMember.objects.get(pk=result["id"])
    assert str(member.home_latitude) == "31.418712"


def test_the_register_and_visit_filters_refuse_odd_values_with_a_400(client, field):
    """ "²" passed isdigit() and int() raised; 2026-02-30 made parse_date raise
    (Django 6); both were 500s (12 Dec 2026)."""
    headers = field.ngo_admin()
    assert client.get("/api/ngo/community-members/", {"admin2": "\u00b2"}, **headers).status_code == 200
    for params in (
        {"from": "2026-02-30"},
        {"to": "2026-13-01"},
        {"from": "0001-01-01"},
        {"from": "2026-12-10", "to": "2026-12-01"},
    ):
        assert client.get("/api/ngo/home-visits/", params, **headers).status_code == 400, params
