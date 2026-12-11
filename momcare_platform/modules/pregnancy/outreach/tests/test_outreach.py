"""Health camps, programmes, beneficiaries and de-identified reports (Phase 10B)."""

from __future__ import annotations

import csv
import io
import json
from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.ngo.models import Ngo
from momcare_platform.core.ngo.tests.fixtures import CLINICAL_KEYS, keys_in, make_app_mother, make_ngo, punjab
from momcare_platform.core.patients.consents import record_consent
from momcare_platform.core.patients.models import (
    CONSENT_NGO_BAND_PROGRAMME,
    CONSENT_VIA_PATIENT_APP,
    CONSENT_WITHDRAWN,
)
from momcare_platform.modules.pregnancy.bands import services as band_services
from momcare_platform.modules.pregnancy.emergencies import services as emergency_services
from momcare_platform.modules.pregnancy.emergencies.models import EmergencyCase
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import post
from momcare_platform.modules.pregnancy.outreach import services
from momcare_platform.modules.pregnancy.outreach.models import Beneficiary, HealthCamp

pytestmark = pytest.mark.django_db


def _json(client, method, url, headers, body=None):
    return getattr(client, method)(url, data=body or {}, content_type="application/json", **headers)


def _camp_body(world, **overrides):
    start = timezone.now() + timedelta(days=3)
    body: dict = {
        "title": "Antenatal check-up camp",
        "description": "Free blood pressure checks, iron tablets and counselling.",
        "services": ["Antenatal check-up", "Iron supplements"],
        "starts_at": start.isoformat(),
        "ends_at": (start + timedelta(hours=6)).isoformat(),
        "admin1": punjab().pk,
        "admin2": world.lahore.pk,
        "address": "Community hall, Township, Lahore",
        "latitude": "31.450000",
        "longitude": "74.300000",
        "resources": [{"item": "BP cuffs", "quantity": 4}],
        "expected_attendance": 80,
        "coordinators": [str(world.coordinator.pk)],
    }
    body.update(overrides)
    return body


# ── Camps ───────────────────────────────────────────────────────────────────


def test_schedule_edit_complete_and_cancel_camps(client, world):
    one = world.ngo_one()
    made = _json(client, "post", "/api/ngo/camps/", one, _camp_body(world))
    assert made.status_code == 201, made.content
    # An impossible date in the list filter is a 400, as in the reports (it was a 500).
    assert client.get("/api/ngo/camps/?from=2026-02-30", **one).status_code == 400
    assert client.get("/api/ngo/camps/?to=soon", **one).status_code == 400
    camp = made.json()
    assert camp["status"] == "scheduled" and camp["coordinators"][0]["id"] == str(world.coordinator.pk)
    assert camp["area"]["district"] == "Lahore" and camp["resources"][0]["item"] == "BP cuffs"
    edited = _json(
        client, "patch", f"/api/ngo/camps/{camp['id']}/", one, {"expected_attendance": 120, "coordinators": []}
    )
    assert edited.json()["expected_attendance"] == 120 and edited.json()["coordinators"] == []
    # Not before it starts.
    early = post(client, f"/api/ngo/camps/{camp['id']}/complete/", one, {"actual_attendance": 50})
    assert early.json()["code"] == "not_started"
    HealthCamp.objects.filter(pk=camp["id"]).update(starts_at=timezone.now() - timedelta(hours=1))
    held = post(client, f"/api/ngo/camps/{camp['id']}/complete/", one, {"actual_attendance": 64})
    assert held.status_code == 200 and held.json()["actual_attendance"] == 64
    assert _json(client, "patch", f"/api/ngo/camps/{camp['id']}/", one, {"title": "x"}).status_code == 400
    other = _json(client, "post", "/api/ngo/camps/", one, _camp_body(world)).json()
    assert post(client, f"/api/ngo/camps/{other['id']}/cancel/", one).json()["code"] == "reason_required"
    assert post(client, f"/api/ngo/camps/{other['id']}/cancel/", one, {"reason": "Flooding"}).status_code == 200


def test_camp_validation_and_tenancy(client, world):
    one = world.ngo_one()
    start = timezone.now() + timedelta(days=1)
    bad: list[dict] = [
        {"ends_at": start.isoformat(), "starts_at": (start + timedelta(hours=1)).isoformat()},
        {"title": "..."},
        {"latitude": "31.4", "longitude": None},
        {"coordinators": [str(world.two.admin.pk)]},  # another NGO's member
        {"admin2": 999999},
        {"starts_at": (timezone.now() - timedelta(days=5)).isoformat(), "ends_at": timezone.now().isoformat()},
    ]
    for overrides in bad:
        assert _json(client, "post", "/api/ngo/camps/", one, _camp_body(world, **overrides)).status_code == 400, (
            overrides
        )
    camp_id = _json(client, "post", "/api/ngo/camps/", one, _camp_body(world)).json()["id"]
    assert client.get(f"/api/ngo/camps/{camp_id}/", **world.ngo_two()).status_code == 404
    assert client.get("/api/ngo/camps/", **world.ngo_two()).json()["count"] == 0
    assert client.get("/api/ngo/camps/", **world.hospital_admin()).status_code == 403


def test_mothers_see_upcoming_camps_nearby(client, world):
    one = world.ngo_one()
    near = _json(client, "post", "/api/ngo/camps/", one, _camp_body(world)).json()
    far = _json(
        client,
        "post",
        "/api/ngo/camps/",
        one,
        _camp_body(world, title="Far camp", latitude="33.700000", longitude="73.000000"),
    ).json()
    cancelled = _json(client, "post", "/api/ngo/camps/", one, _camp_body(world, title="Cancelled camp")).json()
    post(client, f"/api/ngo/camps/{cancelled['id']}/cancel/", one, {"reason": "Rain"})
    # A suspended NGO's camp is hidden.
    hidden = make_ngo("Suspended NGO", band_code="SUS", status=Ngo.STATUS_SUSPENDED)
    start = timezone.now() + timedelta(days=2)
    HealthCamp.objects.create(
        ngo=hidden.ngo,
        title="Hidden",
        starts_at=start,
        ends_at=start + timedelta(hours=2),
        admin1=punjab(),
        admin2=world.lahore,
        address="x",
        latitude=31.45,
        longitude=74.3,
    )
    mother = world.unenrolled_auth()
    nearby = client.get("/api/health-camps/?latitude=31.5204&longitude=74.3587&radius_km=25", **mother).json()
    assert [c["id"] for c in nearby["results"]] == [near["id"]]
    row = nearby["results"][0]
    assert row["ngo"]["name"] == "Edhi Response" and 0 < row["distance_km"] < 25
    assert "coordinators" not in row and "resources" not in row and "expected_attendance" not in row
    by_area = client.get(f"/api/health-camps/?admin1={punjab().pk}&admin2={world.lahore.pk}", **mother).json()
    assert {c["id"] for c in by_area["results"]} == {near["id"], far["id"]}
    # With neither, her profile's area.
    assert client.get("/api/health-camps/", **mother).json()["count"] == 2
    assert client.get("/api/health-camps/?latitude=91&longitude=0", **mother).status_code == 400
    # NaN parses as a Decimal but cannot be compared; "²" passed isdigit() but not int(). Both were 500s.
    assert client.get("/api/health-camps/?latitude=NaN&longitude=74", **mother).status_code == 400
    assert client.get("/api/health-camps/?latitude=31&longitude=74&radius_km=nan", **mother).status_code == 400
    assert client.get("/api/health-camps/?admin1=%C2%B2", **mother).status_code == 400
    assert client.get("/api/health-camps/?latitude=31&longitude=74&radius_km=500", **mother).status_code == 400
    assert client.get("/api/health-camps/").status_code == 401


# ── Programmes and beneficiaries ────────────────────────────────────────────


def _approved_application(world, user=None):
    user = user or world.unenrolled
    application = band_services.submit_mother_application(
        user, ngo=world.one.ngo, admin1=punjab(), admin2=world.lahore, country_code="PK", note="", consent=True
    )
    band_services.decide_application(application, approve=True, note="", by=world.one.admin)
    return application


def _programme(client, world):
    return _json(
        client,
        "post",
        "/api/ngo/programmes/",
        world.ngo_one(),
        {
            "name": "Safe Motherhood Lahore 2027",
            "funder": "Provincial Health Fund",
            "starts_on": "2027-01-01",
            "ends_on": "2027-12-31",
            "target_beneficiaries": 300,
            "target_bands": 150,
        },
    )


def test_programmes_admin_creates_coordinators_read(client, world):
    assert (
        _json(
            client, "post", "/api/ngo/programmes/", world.coordinator_auth(), {"name": "X", "starts_on": "2027-01-01"}
        ).status_code
        == 403
    )
    made = _programme(client, world)
    assert made.status_code == 201, made.content
    body = made.json()
    assert body["targets"]["beneficiaries"] == 300 and body["progress"]["beneficiaries_active"] == 0
    assert _programme(client, world).status_code == 409  # same active name
    assert client.get(f"/api/ngo/programmes/{body['id']}/", **world.coordinator_auth()).status_code == 200
    assert client.get(f"/api/ngo/programmes/{body['id']}/", **world.ngo_two()).status_code == 404
    bad_dates = _json(
        client,
        "post",
        "/api/ngo/programmes/",
        world.ngo_one(),
        {"name": "Y", "starts_on": "2027-05-01", "ends_on": "2027-01-01"},
    )
    assert bad_dates.status_code == 400
    assert post(client, f"/api/ngo/programmes/{body['id']}/close/", world.ngo_one()).json()["status"] == "closed"
    assert post(client, f"/api/ngo/programmes/{body['id']}/close/", world.ngo_one()).json()["code"] == "already_closed"


def test_beneficiaries_are_consent_gated_and_carry_no_clinical_data(client, world):
    programme_id = _programme(client, world).json()["id"]
    application = _approved_application(world)
    band = band_services.add_bands(world.one.ngo, batch="P", by=world.one.admin, quantity=1)[0]
    band_services.allocate(application, by=world.one.admin, device=band, subsidy_level="full")
    coordinator = world.coordinator_auth()
    made = post(
        client,
        "/api/ngo/beneficiaries/",
        coordinator,
        {"programme": programme_id, "band_application": str(application.pk), "eligibility": "eligible"},
    )
    assert made.status_code == 201, made.content
    body = made.json()
    assert body["name"] == "Sana Bibi" and body["area"]["district"] == "Lahore"
    assert body["band_serial"] == band.serial_number and body["consent_active"] is True
    assert keys_in(body) & CLINICAL_KEYS == set()
    again = post(
        client,
        "/api/ngo/beneficiaries/",
        coordinator,
        {"programme": programme_id, "band_application": str(application.pk)},
    )
    assert again.status_code == 409
    progress = client.get(f"/api/ngo/programmes/{programme_id}/", **coordinator).json()["progress"]
    assert progress["beneficiaries_active"] == 1 and progress["bands_held"] == 1
    # She withdraws: her name, area and band disappear at once.
    record_consent(
        purpose=CONSENT_NGO_BAND_PROGRAMME,
        status=CONSENT_WITHDRAWN,
        recorded_by=world.unenrolled,
        recorded_via=CONSENT_VIA_PATIENT_APP,
        user=world.unenrolled,
    )
    hidden = client.get(f"/api/ngo/beneficiaries/{body['id']}/", **coordinator).json()
    assert hidden["name"] is None and hidden["area"] is None and hidden["band_serial"] is None
    assert hidden["consent_active"] is False
    # A withdrawn consent also blocks a new enrolment.
    second_programme = _json(
        client, "post", "/api/ngo/programmes/", world.ngo_one(), {"name": "Second", "starts_on": "2027-01-01"}
    ).json()["id"]
    refused = post(
        client,
        "/api/ngo/beneficiaries/",
        coordinator,
        {"programme": second_programme, "band_application": str(application.pk)},
    )
    assert refused.json()["code"] == "consent_withdrawn"
    exited = post(client, f"/api/ngo/beneficiaries/{body['id']}/exit/", coordinator, {"reason": "Moved away"})
    assert exited.json()["is_active"] is False
    assert client.get(f"/api/ngo/beneficiaries/{body['id']}/", **world.ngo_two()).status_code == 404


def test_only_an_approved_application_of_our_own_can_be_enrolled(client, world):
    programme_id = _programme(client, world).json()["id"]
    pending = band_services.submit_mother_application(
        world.unenrolled, ngo=world.one.ngo, admin1=punjab(), admin2=None, country_code="PK", note="", consent=True
    )
    refused = post(
        client,
        "/api/ngo/beneficiaries/",
        world.ngo_one(),
        {"programme": programme_id, "band_application": str(pending.pk)},
    )
    assert refused.json()["code"] == "not_approved"
    theirs = band_services.submit_mother_application(
        world.enrolled_user,
        ngo=world.two.ngo,
        admin1=punjab(),
        admin2=world.lahore,
        country_code="PK",
        note="",
        consent=True,
    )
    other = post(
        client,
        "/api/ngo/beneficiaries/",
        world.ngo_one(),
        {"programme": programme_id, "band_application": str(theirs.pk)},
    )
    assert other.status_code == 404


# ── Reports ─────────────────────────────────────────────────────────────────


def _activity(client, world, n_emergencies: int):
    """n accepted-and-closed emergencies for NGO one, from n different women."""
    for i in range(n_emergencies):
        mother = make_app_mother(f"report{i}@mother.test", first_name="Zainab")
        case, _ = emergency_services.send_sos(
            mother,
            acknowledged=True,
            admin1=punjab(),
            admin2=world.lahore,
            country_code="PK",
            callback_phone="03331112222",
        )
        emergency_services.accept(case, ngo_id=world.one.ngo.pk, by=world.one.admin)
        for action in ("dispatch", "en_route", "arrive", "hand_over"):
            emergency_services.advance(
                case, action=action, ngo_id=world.one.ngo.pk, by=world.one.admin, ambulance_id=world.ambulance.pk
            )
        emergency_services.close(case, side="ngo", by=world.one.admin, ngo_id=world.one.ngo.pk)


def test_small_counts_are_suppressed(client, world):
    _activity(client, world, 3)
    report = client.get("/api/ngo/reports/", **world.ngo_one()).json()
    em = report["emergencies"]
    assert em["accepted"] == "<5" and em["closed"] == "<5"
    times = em["response_times"]["request_to_arrival"]
    assert times["median_minutes"] is None and times["suppressed"] is True and times["cases"] == "<5"
    assert em["by_district"] == [{"area": "Lahore, Punjab", "cases": "<5"}]
    # Zero describes nobody and is shown; equipment is never suppressed.
    assert report["emergencies"]["cancelled"] == 0
    assert report["bands"]["total"] == 0


def test_enough_cases_give_response_times(client, world):
    _activity(client, world, 5)
    em = client.get("/api/ngo/reports/", **world.ngo_one()).json()["emergencies"]
    assert em["accepted"] == 5 and em["closed"] == 5
    arrival = em["response_times"]["request_to_arrival"]
    assert arrival["cases"] == 5 and arrival["median_minutes"] is not None and arrival["suppressed"] is False


def test_reports_contain_no_identifiers(client, world):
    _activity(client, world, 5)
    programme_id = _programme(client, world).json()["id"]
    application = _approved_application(world)
    post(
        client,
        "/api/ngo/beneficiaries/",
        world.ngo_one(),
        {"programme": programme_id, "band_application": str(application.pk)},
    )
    body = client.get("/api/ngo/reports/?from=2026-01-01", **world.ngo_one())
    csv_body = client.get("/api/ngo/reports/export/?from=2026-01-01", **world.ngo_one())
    assert csv_body.status_code == 200 and csv_body["Content-Type"].startswith("text/csv")
    assert "attachment" in csv_body["Content-Disposition"]
    rows = list(csv.reader(io.StringIO(csv_body.content.decode())))
    assert rows[0] == ["section", "metric", "value"]
    assert ["emergencies", "accepted", "5"] in rows
    text = json.dumps(body.json()) + csv_body.content.decode()
    forbidden = ["Zainab", "Sana", "Bibi", "03331112222", "report0@mother.test", world.ambulance.registration_number]
    forbidden += [str(pk) for pk in EmergencyCase.objects.values_list("pk", flat=True)]
    forbidden += [str(pk) for pk in Beneficiary.objects.values_list("pk", flat=True)]
    forbidden += [str(world.unenrolled.pk), str(application.pk)]
    for value in forbidden:
        assert value not in text, value
    assert keys_in(body.json()) & (CLINICAL_KEYS - {"notes"}) == set()


def test_report_period_validation_and_access(client, world):
    one = world.ngo_one()
    assert client.get("/api/ngo/reports/?from=2026-12-01&to=2026-01-01", **one).status_code == 400
    assert client.get("/api/ngo/reports/?from=2020-01-01&to=2026-01-01", **one).status_code == 400
    assert client.get("/api/ngo/reports/?from=yesterday", **one).status_code == 400
    assert client.get("/api/ngo/reports/", **world.hospital_admin()).status_code == 403
    # Each NGO reports on its own work only.
    _activity(client, world, 5)
    assert client.get("/api/ngo/reports/", **world.ngo_two()).json()["emergencies"]["accepted"] == 0


def test_suppression_rule():
    assert services.people(0) == 0
    assert services.people(1) == "<5" and services.people(4) == "<5"
    assert services.people(5) == 5


def test_a_camp_patch_keeps_what_it_does_not_name(client, world):
    """A PATCH of the title emptied the services; one end alone skipped the
    14-day limit; the district alone was ignored."""
    one = world.ngo_one()
    camp = _json(client, "post", "/api/ngo/camps/", one, _camp_body(world)).json()
    url = f"/api/ngo/camps/{camp['id']}/"

    renamed = _json(client, "patch", url, one, {"title": "Renamed camp"})
    assert renamed.status_code == 200, renamed.content
    assert renamed.json()["services"] == ["Antenatal check-up", "Iron supplements"]

    too_long = (timezone.now() + timedelta(days=30)).isoformat()
    assert _json(client, "patch", url, one, {"ends_at": too_long}).status_code == 400

    moved = _json(client, "patch", url, one, {"admin2": None})
    assert moved.status_code == 200, moved.content
    assert moved.json()["area"]["district"] in (None, "")
