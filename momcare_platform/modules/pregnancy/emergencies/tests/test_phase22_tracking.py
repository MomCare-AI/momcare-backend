"""Live ambulance positions and the ETA, the NGO-raised case, crew accounts
(Phase 22, design N4).

Positions are accepted only while the ambulance is committed to a case and the
NGO's grant is live; every ETA says its provider and whether it is an
estimate; the fixes are read only while her location is shared (RLS); a
coordinator may open an NGO-owned case from an emergency referral."""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import CLINICAL_KEYS, PASSWORD, keys_in
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.emergencies import routing, tracking
from momcare_platform.modules.pregnancy.emergencies.models import (
    AmbulancePosition,
    CrewMember,
    EmergencyAccessGrant,
    EmergencyCase,
)
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import (
    count_as,
    login,
    post,
    probe_role,
    sos,
)

pytestmark = pytest.mark.django_db

FIELD = "/api/ngo/field/ambulance"


def _field_worker(ngo, email: str) -> User:
    return User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name="Imran",
        last_name="Driver",
        role=Role.objects.get(code=settings.ROLE_NGO_FIELD_WORKER),
        ngo=ngo,
    )


@pytest.fixture
def crew(client, world):
    """A driver of NGO one's ambulance whose field-app account posts fixes."""
    account = _field_worker(world.one.ngo, "driver@edhi.test")
    member = CrewMember.objects.create(
        ngo=world.one.ngo, ambulance=world.ambulance, name="Imran Driver", phone="03001112233", user=account
    )
    return type(
        "Crew", (), {"account": account, "member": member, "auth": lambda self: login(client, account.email)}
    )()


def _fix(minutes_ago: float = 0, lat="31.500000", lng="74.300000", **extra) -> dict:
    return {
        "client_id": str(uuid.uuid4()),
        "latitude": lat,
        "longitude": lng,
        "accuracy_m": 15,
        "speed_kmh": 42.37,
        "heading_deg": 90,
        "recorded_at": (timezone.now() - timedelta(minutes=minutes_ago)).isoformat(),
        **extra,
    }


def _positions(client, headers, items, url=f"{FIELD}/positions/"):
    return post(client, url, headers, {"items": items})


def _dispatched(client, world) -> str:
    """Her SOS (enrolled at the hospital), accepted and dispatched by NGO one
    with its ambulance."""
    case_id = sos(client, world.enrolled_auth()).json()["case"]["id"]
    headers = world.ngo_one()
    assert post(client, f"/api/ngo/emergencies/{case_id}/accept/", headers).status_code == 200
    dispatched = post(
        client, f"/api/ngo/emergencies/{case_id}/dispatch/", headers, {"ambulance": str(world.ambulance.pk)}
    )
    assert dispatched.status_code == 200, dispatched.content
    # Dispatched ten minutes ago, so the test's fixes fall after it.
    EmergencyCase.objects.filter(pk=case_id).update(dispatched_at=timezone.now() - timedelta(minutes=10))
    return case_id


# ── Accepted only on a live case ────────────────────────────────────────────


def test_positions_are_refused_outside_a_live_case(client, world, crew):
    headers = crew.auth()
    refused = _positions(client, headers, [_fix()])
    assert refused.status_code == 409 and refused.json()["code"] == "no_live_case"
    assert not AmbulancePosition.objects.exists()

    case_id = _dispatched(client, world)
    accepted = _positions(client, headers, [_fix(2), _fix(1)])
    assert accepted.status_code == 200, accepted.content
    assert accepted.json()["counts"]["created"] == 2
    assert accepted.json()["case"] == {"id": case_id, "status": "dispatched"}

    for action in ("en-route", "arrive", "hand-over"):
        post(client, f"/api/ngo/emergencies/{case_id}/{action}/", world.ngo_one())
    after_handover = _positions(client, headers, [_fix()])
    assert after_handover.status_code == 409 and after_handover.json()["code"] == "no_live_case"
    assert AmbulancePosition.objects.count() == 2


def test_a_fix_before_the_dispatch_is_rejected_and_a_replay_stores_nothing(client, world, crew):
    _dispatched(client, world)
    headers = crew.auth()
    fix = _fix(0.5)
    first = _positions(client, headers, [fix, _fix(90)]).json()
    assert [r["status"] for r in first["results"]] == ["created", "rejected"]
    assert first["results"][1]["errors"]["code"] == "before_dispatch"
    replay = _positions(client, headers, [fix]).json()
    assert replay["results"][0]["status"] == "duplicate"
    # Idempotent on (ambulance, recorded_at): another client id, same instant.
    again = _positions(client, headers, [{**fix, "client_id": str(uuid.uuid4())}]).json()
    assert again["results"][0]["status"] == "duplicate"
    assert AmbulancePosition.objects.count() == 1


def test_positions_are_validated(client, world, crew):
    _dispatched(client, world)
    headers = crew.auth()
    bad = _positions(
        client,
        headers,
        [_fix(lat="95"), _fix(heading_deg=400), _fix(minutes_ago=-30), {**_fix(), "recorded_at": "yesterday"}],
    ).json()
    assert [r["status"] for r in bad["results"]] == ["rejected"] * 4
    phone = _positions(client, headers, [_fix(lat=31.5123456789, lng=74.3123456789)]).json()
    assert phone["results"][0]["status"] == "created"
    stored = AmbulancePosition.objects.get()
    assert stored.latitude == Decimal("31.512346") and stored.speed_kmh == Decimal("42.4")


def test_only_its_crew_posts_from_the_app_and_a_coordinator_relays_for_its_own_fleet(client, world, crew):
    _dispatched(client, world)
    stranger = _field_worker(world.one.ngo, "not-crew@edhi.test")
    response = _positions(client, login(client, stranger.email), [_fix()])
    assert response.status_code == 409 and response.json()["code"] == "not_crew"
    # The portal relay: this NGO's ambulance only; another NGO's is a 404.
    relay = f"/api/ngo/ambulances/{world.ambulance.pk}/positions/"
    assert _positions(client, world.coordinator_auth(), [_fix()], url=relay).status_code == 200
    assert _positions(client, world.ngo_two(), [_fix()], url=relay).status_code == 404
    assert AmbulancePosition.objects.get().source == AmbulancePosition.SOURCE_PORTAL
    # A field worker never reaches the portal's relay.
    assert _positions(client, crew.auth(), [_fix()], url=relay).status_code == 403


def test_positions_stop_when_the_ngos_access_ends(client, world, crew):
    case_id = _dispatched(client, world)
    EmergencyAccessGrant.objects.filter(case_id=uuid.UUID(case_id)).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    response = _positions(client, crew.auth(), [_fix()])
    assert response.status_code == 409 and response.json()["code"] == "access_ended"


# ── The ETA ─────────────────────────────────────────────────────────────────


def test_every_eta_names_its_provider_and_says_it_is_an_estimate(client, world, crew):
    case_id = _dispatched(client, world)
    posted = _positions(client, crew.auth(), [_fix(1)]).json()
    eta = posted["eta"]
    assert eta["leg"] == "to_her" and eta["status"] == "ok"
    assert eta["provider"] == "straight_line" and eta["estimate"] is True and "estimate" in eta["basis"]
    assert eta["distance_km"] > 0 and eta["minutes"] is not None and eta["last_fix_age_seconds"] >= 0
    case = EmergencyCase.objects.get(pk=case_id)
    assert case.eta_provider == "straight_line" and case.eta_at is not None

    ngo_view = client.get(f"/api/ngo/emergencies/{case_id}/", **world.ngo_one()).json()
    assert ngo_view["eta"]["provider"] == "straight_line" and ngo_view["eta_provider"] == "straight_line"
    # Her app: time, distance, provider inside the ETA (the ambulance's point
    # is its own key, tested below).
    mine = client.get("/api/my-emergency/", **world.enrolled_auth()).json()["case"]
    assert mine["eta"]["provider"] == "straight_line" and mine["eta"]["estimate"] is True
    assert not {"latitude", "longitude", "ambulance_position", "positions"} & keys_in(mine["eta"])
    # The case's hospital: the ETA and the latest fix, never the track.
    hospital = client.get(f"/api/emergencies/{case_id}/", **world.hospital_admin()).json()
    assert hospital["eta"]["provider"] == "straight_line"
    assert hospital["eta"]["ambulance_position"]["latitude"] == 31.5
    assert "positions" not in keys_in(hospital)


def test_her_app_sees_the_ambulance_only_while_it_is_coming_to_her(client, world, crew):
    """21 Dec 2026: her map shows the ambulance moving towards her -- its
    latest fix only, never the track, and only while it is on its way and the
    NGO's access is live."""
    case_id = _dispatched(client, world)

    def mine():
        return client.get("/api/my-emergency/", **world.enrolled_auth()).json()["case"]

    assert mine()["ambulance_position"] is None  # dispatched, no fix yet
    _positions(client, crew.auth(), [_fix(2, lat="31.400000"), _fix(1, lat="31.450000")])
    seen = mine()["ambulance_position"]
    assert seen["latitude"] == 31.45 and seen["longitude"] == 74.3  # the newest fix only
    assert set(seen) == {"latitude", "longitude", "heading_deg", "recorded_at", "stale"}
    assert seen["stale"] is False
    assert "positions" not in keys_in(mine())  # never the track

    post(client, f"/api/ngo/emergencies/{case_id}/en-route/", world.ngo_one())
    assert mine()["ambulance_position"]["latitude"] == 31.45

    # The NGO's access ends: so does her view of the ambulance.
    grants = EmergencyAccessGrant.objects.filter(case_id=uuid.UUID(case_id))
    expiry = grants.get().expires_at
    grants.update(expires_at=timezone.now() - timedelta(minutes=1))
    assert mine()["ambulance_position"] is None
    grants.update(expires_at=expiry)

    # Once it has reached her she is with the crew: no point any more.
    post(client, f"/api/ngo/emergencies/{case_id}/arrive/", world.ngo_one())
    assert mine()["ambulance_position"] is None


def test_an_old_fix_is_marked_stale_for_her(client, world, crew):
    _dispatched(client, world)
    minutes = settings.MOMCARE_AMBULANCE_POSITION_STALE_MINUTES + 1
    _positions(client, crew.auth(), [_fix(minutes)])
    seen = client.get("/api/my-emergency/", **world.enrolled_auth()).json()["case"]["ambulance_position"]
    assert seen is not None and seen["stale"] is True


def test_the_eta_to_the_hospital_needs_its_coordinates(client, world, crew):
    case_id = _dispatched(client, world)
    headers = world.ngo_one()
    post(client, f"/api/ngo/emergencies/{case_id}/en-route/", headers)
    post(client, f"/api/ngo/emergencies/{case_id}/arrive/", headers)
    _positions(client, crew.auth(), [_fix(0.2)])
    eta = client.get(f"/api/ngo/emergencies/{case_id}/", **headers).json()["eta"]
    assert eta["leg"] == "to_hospital" and eta["status"] == "destination_not_located"
    assert eta["destination"]["located"] is False and eta["eta_at"] is None

    location = world.patient.location
    url = f"/api/locations/{location.pk}/coordinates/"
    body = {"latitude": "31.481000", "longitude": "74.303000"}
    assert client.put(url, body, content_type="application/json", **world.provider_auth()).status_code == 403
    assert client.put(url, body, content_type="application/json", **world.other_hospital_admin()).status_code == 404
    half = {"latitude": "31.481000", "longitude": None}
    assert client.put(url, half, content_type="application/json", **world.hospital_admin()).status_code == 400
    saved = client.put(url, body, content_type="application/json", **world.hospital_admin())
    assert saved.status_code == 200 and saved.json()["latitude"] == "31.481000"
    eta = client.get(f"/api/ngo/emergencies/{case_id}/", **headers).json()["eta"]
    assert eta["status"] == "ok" and eta["destination"] == {
        "name": f"Mayo Hospital - {location.name}",
        "located": True,
    }
    assert eta["provider"] == "straight_line"


def test_the_osrm_provider_and_its_fallback(client, world, crew, settings, monkeypatch):
    settings.MOMCARE_ROUTING_OSRM_URL = "http://osrm.internal:5000"
    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append(url)
        request = httpx.Request("GET", url)
        return httpx.Response(
            200, request=request, json={"code": "Ok", "routes": [{"distance": 5300.0, "duration": 600.0}]}
        )

    monkeypatch.setattr(routing.httpx, "get", fake_get)
    _dispatched(client, world)
    eta = _positions(client, crew.auth(), [_fix(0.1)]).json()["eta"]
    assert eta["provider"] == "osrm" and eta["estimate"] is False and eta["distance_km"] == 5.3
    assert calls and calls[0].startswith("http://osrm.internal:5000/route/v1/driving/74.300000,31.500000;")

    def broken(url, params=None, timeout=None):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(routing.httpx, "get", broken)
    estimate = routing.route(31.5, 74.3, 31.6, 74.4)
    assert estimate.provider == "straight_line" and estimate.estimate is True
    assert estimate.fallback_reason == "provider_unavailable"


def test_the_straight_line_estimate_is_the_stated_arithmetic(settings):
    settings.MOMCARE_ROUTING_OSRM_URL = ""
    estimate = routing.route(31.5, 74.3, 31.5, 74.4)
    from momcare_platform.modules.pregnancy.outreach.services import distance_km  # noqa: PLC0415

    road = distance_km(31.5, 74.3, 31.5, 74.4) * 1.4
    assert estimate.distance_km == round(road, 2)
    assert estimate.duration_seconds == round(road / 30 * 3600)


# ── The track ───────────────────────────────────────────────────────────────


def test_the_track_is_the_owners_only_and_ends_with_the_case(client, world, crew):
    case_id = _dispatched(client, world)
    _positions(client, crew.auth(), [_fix(3), _fix(2), _fix(1)])
    url = f"/api/ngo/emergencies/{case_id}/track/"
    track = client.get(url, **world.ngo_one()).json()
    assert track["access"]["active"] is True and len(track["positions"]) == 3
    assert track["latest"]["recorded_at"] == track["positions"][-1]["recorded_at"]
    assert keys_in(track) & CLINICAL_KEYS == set()
    assert client.get(url, **world.ngo_two()).status_code == 404
    assert client.get(url, **world.hospital_admin()).status_code == 403

    headers = world.ngo_one()
    for action in ("en-route", "arrive", "hand-over"):
        post(client, f"/api/ngo/emergencies/{case_id}/{action}/", headers)
    post(client, f"/api/ngo/emergencies/{case_id}/close/", headers)
    closed = client.get(url, **headers).json()
    assert closed["access"]["active"] is False and closed["positions"] == [] and closed["eta"] is None


def test_the_crews_app_sees_its_ambulance_and_case(client, world, crew):
    idle = client.get(f"{FIELD}/", **crew.auth()).json()
    assert idle["crew"]["name"] == "Imran Driver" and idle["case"] is None
    assert idle["ambulance"]["registration_number"] == "LEA-1234"
    case_id = _dispatched(client, world)
    busy = client.get(f"{FIELD}/", **crew.auth()).json()
    assert busy["case"]["id"] == case_id and busy["case"]["location"]["latitude"] is not None
    assert keys_in(busy) & CLINICAL_KEYS == set()
    # Not crew: told so, nothing else.
    stranger = _field_worker(world.one.ngo, "other@edhi.test")
    assert client.get(f"{FIELD}/", **login(client, stranger.email)).json()["crew"] is None


def test_a_crew_account_is_one_of_the_ngos_own(client, world):
    account = _field_worker(world.one.ngo, "paramedic@edhi.test")
    far = _field_worker(world.two.ngo, "far@rescue.test")
    created = post(
        client, "/api/ngo/crew/", world.ngo_one(), {"name": "Asif", "phone": "03001234567", "user": str(account.pk)}
    )
    assert created.status_code == 201 and created.json()["user"]["id"] == str(account.pk)
    member_id = created.json()["id"]
    other = client.patch(
        f"/api/ngo/crew/{member_id}/", {"user": str(far.pk)}, content_type="application/json", **world.ngo_one()
    )
    assert other.status_code == 400
    twice = post(
        client,
        "/api/ngo/crew/",
        world.ngo_one(),
        {"name": "Asif Khan", "phone": "03001234568", "user": str(account.pk)},
    )
    assert twice.status_code == 409 and twice.json()["code"] == "account_already_crew"
    unlink = client.patch(
        f"/api/ngo/crew/{member_id}/", {"user": None}, content_type="application/json", **world.ngo_one()
    )
    assert unlink.status_code == 200 and unlink.json()["user"] is None


# ── RLS: the fixes are shared only while her location is ───────────────────


def test_rls_positions_are_read_only_while_her_location_is_shared(client, world, crew):
    case_id = _dispatched(client, world)
    _positions(client, crew.auth(), [_fix(1)])
    table = "emergencies_ambulanceposition"
    hospital, one, two = world.hospital.org.pk, world.one.ngo.pk, world.two.ngo.pk
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        seen = (
            count_as(cursor, role, table, ngo=one),
            count_as(cursor, role, table, ngo=two),
            count_as(cursor, role, table, org=hospital),
            count_as(cursor, role, table, org=world.other_hospital.org.pk),
            count_as(cursor, role, table),
        )
    assert seen == (1, 0, 1, 0, 0)

    headers = world.ngo_one()
    for action in ("en-route", "arrive", "hand-over"):
        post(client, f"/api/ngo/emergencies/{case_id}/{action}/", headers)
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        # Handed over: the vehicle is no longer committed, the hospital's view
        # closes; the grant is still live until the close.
        assert count_as(cursor, role, table, org=hospital) == 0
        assert count_as(cursor, role, table, ngo=one) == 1
    post(client, f"/api/ngo/emergencies/{case_id}/close/", headers)
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        assert count_as(cursor, role, table, ngo=one) == 0


def test_a_fix_is_never_changed_and_only_the_bypass_removes_one(client, world, crew):
    _dispatched(client, world)
    _positions(client, crew.auth(), [_fix(1)])
    import psycopg  # noqa: PLC0415

    for statement, bypass in (
        ("UPDATE emergencies_ambulanceposition SET latitude = 0", True),
        ("DELETE FROM emergencies_ambulanceposition", False),
    ):
        with connection.cursor() as cursor:
            cursor.execute("SAVEPOINT guard")
            cursor.execute("SELECT set_config('app.rls_bypass', %s, true)", ["on" if bypass else ""])
            with pytest.raises(Exception) as refused:  # noqa: PT011 - the driver's own error class
                cursor.execute(statement)
            cursor.execute("ROLLBACK TO SAVEPOINT guard")
        assert isinstance(refused.value.__cause__, psycopg.errors.InsufficientPrivilege)
    assert AmbulancePosition.objects.count() == 1


def test_prune_keeps_a_finished_cases_first_and_last_fix(client, world, crew):
    case_id = _dispatched(client, world)
    _positions(client, crew.auth(), [_fix(4), _fix(3), _fix(2), _fix(1)])
    headers = world.ngo_one()
    for action in ("en-route", "arrive", "hand-over"):
        post(client, f"/api/ngo/emergencies/{case_id}/{action}/", headers)
    post(client, f"/api/ngo/emergencies/{case_id}/close/", headers)
    call_command("prune_ambulance_positions")
    assert AmbulancePosition.objects.count() == 4  # not yet past the retention
    EmergencyCase.objects.filter(pk=case_id).update(closed_at=timezone.now() - timedelta(days=31))
    call_command("prune_ambulance_positions", "--dry-run")
    assert AmbulancePosition.objects.count() == 4
    call_command("prune_ambulance_positions")
    kept = list(AmbulancePosition.objects.order_by("recorded_at").values_list("recorded_at", flat=True))
    assert len(kept) == 2
    with connection.cursor():
        assert tracking.prune() == 0  # idempotent


# ── An NGO's own emergency from an emergency referral ──────────────────────


def _member_and_referral(world, *, urgency="emergency", home=True):
    from momcare_platform.modules.pregnancy.community import referrals as community_referrals  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.community import services as community  # noqa: PLC0415

    ngo, admin = world.one.ngo, world.one.admin
    data = {"name": "Rukhsana Bibi", "phone": "03211234567", "admin1": world.patient.admin1, "admin2": world.lahore}
    if home:
        data |= {"home_latitude": Decimal("31.520000"), "home_longitude": Decimal("74.350000")}
    member, _ = community.create_member(
        ngo,
        data=data,
        consent={"status": "granted", "method": "verbal", "text_version": "2026-12-04", "home_location": home},
        by=admin,
        via="ngo_portal",
    )
    referral, _ = community_referrals.send(
        ngo=ngo,
        member=member,
        to_organization_id=world.hospital.org.pk,
        urgency=urgency,
        signs=["vaginal_bleeding"] if urgency == "emergency" else [],
        consent={"acknowledged": True, "method": "verbal", "text_version": "2026-12-04"},
        by=admin,
    )
    return member, referral


def test_a_coordinator_opens_an_ngo_owned_case_from_an_emergency_referral(client, world):
    member, referral = _member_and_referral(world)
    url = f"/api/ngo/referrals/{referral.pk}/emergency/"
    response = post(client, url, world.coordinator_auth(), {"severity": "critical"})
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["source"] == "ngo_field" and body["status"] == "accepted" and body["is_owner"] is True
    assert body["location"]["latitude"] == 31.52  # her home, with her home_location consent
    assert body["callback_phone"] == "03211234567" and body["community_referral_id"] == str(referral.pk)
    assert keys_in(body) & CLINICAL_KEYS == set()
    case = EmergencyCase.objects.get(pk=body["id"])
    assert case.owner_ngo_id == world.one.ngo.pk and case.organization_id == world.hospital.org.pk
    assert case.location_consent_basis == "ngo_recorded" and not case.offers.exists()
    # The hospital it is going to reads it like any of its cases.
    assert client.get(f"/api/emergencies/{case.pk}/", **world.hospital_admin()).status_code == 200
    # Once per referral; never another NGO's referral; never a routine one.
    again = post(client, url, world.coordinator_auth())
    assert again.status_code == 409 and again.json()["code"] == "case_already_open"
    assert post(client, url, world.ngo_two()).status_code == 404
    _member2, routine = _member_and_referral(world, urgency="routine", home=False)
    refused = post(client, f"/api/ngo/referrals/{routine.pk}/emergency/", world.coordinator_auth())
    assert refused.status_code == 409 and refused.json()["code"] == "not_emergency_referral"


def test_without_her_home_location_consent_the_case_has_no_point_unless_given(client, world):
    _member, referral = _member_and_referral(world, home=False)
    url = f"/api/ngo/referrals/{referral.pk}/emergency/"
    body = post(client, url, world.coordinator_auth(), {"address": "Near the mosque, Chak 12"}).json()
    assert body["location"]["latitude"] is None and body["location"]["address"] == "Near the mosque, Chak 12"


def test_a_field_worker_cannot_open_an_ngo_case(client, world):
    _member, referral = _member_and_referral(world)
    worker = _field_worker(world.one.ngo, "worker@edhi.test")
    response = post(client, f"/api/ngo/referrals/{referral.pk}/emergency/", login(client, worker.email))
    assert response.status_code == 403


def test_hospital_payloads_name_no_ngo_member(client, world, crew):
    case_id = _dispatched(client, world)
    _positions(client, crew.auth(), [_fix(1)])
    body = client.get(f"/api/emergencies/{case_id}/", **world.hospital_admin()).json()
    # The hospital sees the responder and the ETA, never the crew's account.
    assert "crew" not in keys_in(body) and crew.account.email not in str(body)
    assert DEFAULT_PASSWORD  # (fixture import kept for parity with the hospital logins)


@pytest.mark.parametrize(
    "content",
    [
        b'[{"code": "Ok"}]',
        b'{"code": "Ok", "routes": [{"distance": 5300.0, "duration": Infinity}]}',
        b'{"code": "Ok", "routes": [{"distance": -1, "duration": 600}]}',
        b'{"code": "Ok", "routes": "none"}',
    ],
)
def test_an_odd_osrm_answer_falls_back_to_the_straight_line(settings, monkeypatch, content):
    """A JSON array, or a duration of Infinity, was a 500 on the track."""
    settings.MOMCARE_ROUTING_OSRM_URL = "http://osrm.internal:5000"

    def odd(url, params=None, timeout=None):
        return httpx.Response(200, request=httpx.Request("GET", url), content=content)

    monkeypatch.setattr(routing.httpx, "get", odd)
    estimate = routing.route(31.5, 74.3, 31.6, 74.4)
    assert estimate.provider == "straight_line" and estimate.fallback_reason == "provider_unavailable"
