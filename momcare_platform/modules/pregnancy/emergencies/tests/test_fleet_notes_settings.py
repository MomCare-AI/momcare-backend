"""Ambulances and crews, coordination notes, NGO notifications and settings
(Phase 10B)."""

from __future__ import annotations

import pytest

from momcare_platform.core.notifications.models import Notification, NotificationPreference
from momcare_platform.modules.pregnancy.bands import services as band_services
from momcare_platform.modules.pregnancy.emergencies.models import Ambulance, CoordinationNote, CrewMember
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import post, sos

pytestmark = pytest.mark.django_db


def _json(client, method, url, headers, body=None):
    return getattr(client, method)(url, data=body or {}, content_type="application/json", **headers)


# ── Ambulances and crews ────────────────────────────────────────────────────


def test_fleet_crud_and_tenancy(client, world):
    one = world.ngo_one()
    created = _json(
        client,
        "post",
        "/api/ngo/ambulances/",
        one,
        {
            "registration_number": "LES-4321",
            "vehicle_type": "als",
            "capacity": 2,
            "base_admin1": world.lahore.parent_id,
            "base_admin2": world.lahore.pk,
            "base_address": "Rescue station, Ferozepur Road",
        },
    )
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["status"] == "available" and body["base_area"]["district"] == "Lahore"
    duplicate = _json(client, "post", "/api/ngo/ambulances/", one, {"registration_number": "les-4321"})
    assert duplicate.status_code == 409
    assert _json(client, "post", "/api/ngo/ambulances/", one, {"registration_number": "!"}).status_code == 400
    assert (
        _json(client, "post", "/api/ngo/ambulances/", one, {"registration_number": "X-1", "capacity": 0}).status_code
        == 400
    )
    patched = _json(client, "patch", f"/api/ngo/ambulances/{body['id']}/", one, {"status": "off"})
    assert patched.json()["status"] == "off"
    # "busy" is never stored: it cannot be set by hand.
    assert _json(client, "patch", f"/api/ngo/ambulances/{body['id']}/", one, {"status": "busy"}).status_code == 400
    listed = client.get("/api/ngo/ambulances/?status=off", **one).json()
    assert [a["id"] for a in listed["results"]] == [body["id"]]
    # Another NGO's vehicle is a 404, and theirs never shows in our list.
    two = world.ngo_two()
    assert client.get(f"/api/ngo/ambulances/{body['id']}/", **two).status_code == 404
    assert (
        _json(client, "patch", f"/api/ngo/ambulances/{body['id']}/", two, {"status": "available"}).status_code == 404
    )
    assert client.get("/api/ngo/ambulances/", **two).json()["count"] == 1
    # Hospitals and mothers have no fleet access.
    assert client.get("/api/ngo/ambulances/", **world.hospital_admin()).status_code == 403
    assert client.get("/api/ngo/ambulances/", **world.enrolled_auth()).status_code == 403


def test_a_busy_ambulance_cannot_be_deactivated(client, world):
    one = world.ngo_one()
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    post(client, f"/api/ngo/emergencies/{case_id}/accept/", one)
    post(client, f"/api/ngo/emergencies/{case_id}/dispatch/", one, {"ambulance": str(world.ambulance.pk)})
    refused = post(client, f"/api/ngo/ambulances/{world.ambulance.pk}/deactivate/", one)
    assert refused.json()["code"] == "ambulance_busy"
    spare = Ambulance.objects.create(ngo=world.one.ngo, registration_number="SPARE-1")
    assert post(client, f"/api/ngo/ambulances/{spare.pk}/deactivate/", one, {"reason": "Sold"}).status_code == 200
    assert Ambulance.objects.get(pk=spare.pk).is_active is False


def test_crew_members(client, world):
    one = world.ngo_one()
    made = _json(
        client,
        "post",
        "/api/ngo/crew/",
        one,
        {"name": "Bilal Khan", "role": "paramedic", "phone": "03211234567", "ambulance": str(world.ambulance.pk)},
    )
    assert made.status_code == 201, made.content
    assert made.json()["ambulance_id"] == str(world.ambulance.pk)
    # Another NGO's ambulance cannot be named.
    other = _json(
        client,
        "post",
        "/api/ngo/crew/",
        one,
        {"name": "Ali Raza", "phone": "03211234568", "ambulance": str(world.other_ambulance.pk)},
    )
    assert other.status_code == 400
    assert _json(client, "post", "/api/ngo/crew/", one, {"name": "A1", "phone": "03211234569"}).status_code == 400
    assert _json(client, "post", "/api/ngo/crew/", one, {"name": "Ali Raza", "phone": "12"}).status_code == 400
    fleet = client.get(f"/api/ngo/ambulances/{world.ambulance.pk}/", **one).json()
    assert [c["name"] for c in fleet["crew"]] == ["Bilal Khan"]
    member_id = made.json()["id"]
    assert client.get(f"/api/ngo/crew/{member_id}/", **world.ngo_two()).status_code == 404
    assert _json(client, "patch", f"/api/ngo/crew/{member_id}/", one, {"phone": "03219999999"}).status_code == 200
    assert post(client, f"/api/ngo/crew/{member_id}/deactivate/", one).status_code == 200
    assert not CrewMember.objects.get(pk=member_id).is_active
    assert client.get("/api/ngo/crew/", **one).json()["count"] == 0


# ── Coordination notes ──────────────────────────────────────────────────────


def _accepted_case(client, world):
    case_id = sos(client, world.enrolled_auth()).json()["case"]["id"]
    post(client, f"/api/ngo/emergencies/{case_id}/accept/", world.ngo_one())
    return case_id


def test_notes_on_a_case_between_exactly_two_tenants(client, world):
    case_id = _accepted_case(client, world)
    one, hospital = world.ngo_one(), world.provider_auth()
    sent = post(client, "/api/ngo/coordination-notes/", one, {"case": case_id, "body": "Crew 10 minutes out."})
    assert sent.status_code == 201, sent.content
    reply = post(client, "/api/coordination-notes/", hospital, {"case": case_id, "body": "Labour ward is ready."})
    assert reply.status_code == 201
    for headers, url in ((one, "/api/ngo/coordination-notes/"), (hospital, "/api/coordination-notes/")):
        rows = client.get(f"{url}?case={case_id}", **headers).json()["results"]
        assert [r["side"] for r in rows] == ["ngo", "hospital"]
    # Each side was told about the other's note.
    assert Notification.objects.filter(notification_type="coordination_note_added", ngo=world.one.ngo).exists()
    assert Notification.objects.filter(
        notification_type="coordination_note_added", recipient=world.hospital.admin
    ).exists()
    # Nobody else: another hospital, the NGO that did not accept, her.
    assert client.get(f"/api/coordination-notes/?case={case_id}", **world.other_hospital_admin()).status_code == 404
    assert client.get(f"/api/ngo/coordination-notes/?case={case_id}", **world.ngo_two()).status_code == 404
    assert (
        post(client, "/api/ngo/coordination-notes/", world.ngo_two(), {"case": case_id, "body": "x"}).status_code
        == 404
    )
    assert client.get(f"/api/coordination-notes/?case={case_id}", **world.enrolled_auth()).status_code == 403


def test_notes_need_both_sides_and_one_subject(client, world):
    # A pre-enrolment SOS has no hospital until the NGO names a destination.
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    post(client, f"/api/ngo/emergencies/{case_id}/accept/", world.ngo_one())
    refused = post(client, "/api/ngo/coordination-notes/", world.ngo_one(), {"case": case_id, "body": "x"})
    assert refused.json()["code"] == "no_hospital"
    # A request nobody accepted has no NGO to write to.
    requested = client.post(
        "/api/emergencies/",
        data={"patient": str(world.patient.pk), "severity": "urgent", "consent_confirmed": True},
        content_type="application/json",
        **world.provider_auth(),
    ).json()["id"]
    pending = post(client, "/api/coordination-notes/", world.provider_auth(), {"case": requested, "body": "x"})
    assert pending.json()["code"] == "no_responder"
    assert post(client, "/api/coordination-notes/", world.provider_auth(), {"body": "x"}).status_code == 400
    assert (
        post(client, "/api/coordination-notes/", world.provider_auth(), {"case": requested, "body": "  "}).status_code
        == 400
    )


def test_notes_on_a_band_lent_to_the_hospital(client, world):
    band = band_services.add_bands(world.one.ngo, batch="B", by=world.one.admin, quantity=1)[0]
    loan = band_services.lend_to_hospital(
        band, organization_id=world.hospital.org.pk, by=world.one.admin, subsidy_level="full"
    )
    sent = post(
        client,
        "/api/ngo/coordination-notes/",
        world.ngo_one(),
        {"band_loan": str(loan.pk), "body": "Due back Friday."},
    )
    assert sent.status_code == 201
    hospital_rows = client.get(f"/api/coordination-notes/?band={band.pk}", **world.hospital_admin()).json()
    assert [r["body"] for r in hospital_rows["results"]] == ["Due back Friday."]
    assert (
        post(
            client, "/api/coordination-notes/", world.hospital_admin(), {"band": str(band.pk), "body": "Noted."}
        ).status_code
        == 201
    )
    assert client.get(f"/api/coordination-notes/?band={band.pk}", **world.other_hospital_admin()).status_code == 404
    assert CoordinationNote.objects.filter(band_loan=loan).count() == 2
    # A mother's loan is not a hospital's business.
    mother_band = band_services.add_bands(world.one.ngo, batch="B", by=world.one.admin, quantity=1)[0]
    application = band_services.submit_mother_application(
        world.unenrolled,
        ngo=world.one.ngo,
        admin1=world.lahore.parent,
        admin2=None,
        country_code="PK",
        note="",
        consent=True,
    )
    band_services.decide_application(application, approve=True, note="", by=world.one.admin)
    mother_loan = band_services.allocate(application, by=world.one.admin, device=mother_band, subsidy_level="full")
    refused = post(
        client, "/api/ngo/coordination-notes/", world.ngo_one(), {"band_loan": str(mother_loan.pk), "body": "x"}
    )
    assert refused.json()["code"] == "not_a_hospital_loan"


# ── NGO notifications and settings ──────────────────────────────────────────


def test_ngo_members_get_a_feed_of_their_own(client, world):
    sos(client, world.unenrolled_auth())
    coordinator = world.coordinator_auth()
    feed = client.get("/api/ngo/notifications/", **coordinator).json()
    assert feed["unread_count"] == 1 and feed["results"][0]["notification_type"] == "emergency_requested"
    assert feed["results"][0]["target"]["kind"] == "emergency"
    note_id = feed["results"][0]["id"]
    # Somebody else's notification is a 404.
    assert post(client, f"/api/ngo/notifications/{note_id}/mark-read/", world.ngo_two()).status_code == 404
    assert post(client, f"/api/ngo/notifications/{note_id}/mark-read/", coordinator).status_code == 200
    assert client.get("/api/ngo/notifications/unread-count/", **coordinator).json()["unread_count"] == 0
    assert post(client, "/api/ngo/notifications/mark-all-read/", world.ngo_one()).status_code == 200
    assert client.get("/api/ngo/notifications/", **world.hospital_admin()).status_code == 403


def test_a_member_mutes_only_mutable_types(client, world):
    headers = world.ngo_one()
    refused = _json(
        client, "patch", "/api/ngo/notification-preferences/", headers, {"muted_in_app_types": ["emergency_requested"]}
    )
    assert refused.status_code == 400
    muted = _json(
        client,
        "patch",
        "/api/ngo/notification-preferences/",
        headers,
        {"muted_in_app_types": ["band_application_received"]},
    )
    assert muted.status_code == 200 and muted.json()["muted_in_app_types"] == ["band_application_received"]
    assert NotificationPreference.objects.get(user=world.one.admin).muted_in_app_types == ["band_application_received"]
    band_services.submit_mother_application(
        world.unenrolled,
        ngo=world.one.ngo,
        admin1=world.lahore.parent,
        admin2=None,
        country_code="PK",
        note="",
        consent=True,
    )
    received = Notification.objects.filter(notification_type="band_application_received")
    # The coordinator still hears; the admin who muted it does not.
    assert set(received.values_list("recipient_id", flat=True)) == {world.coordinator.pk}
    # Emergencies always arrive, mute or not.
    sos(client, world.unenrolled_auth())
    assert Notification.objects.filter(notification_type="emergency_requested", recipient=world.one.admin).exists()


def test_settings_page_and_profile_edit(client, world):
    admin, coordinator = world.ngo_one(), world.coordinator_auth()
    page = client.get("/api/ngo/settings/", **coordinator).json()
    assert page["profile"]["name"] == "Edhi Response"
    assert page["profile_editable"] is False and page["members"]["can_manage"] is False
    assert page["members"]["active"] == 2 and page["members"]["manage_url"] == "/api/ngo/members/"
    assert "mutable_types" in page["notification_preferences"]
    assert _json(client, "patch", "/api/ngo/profile/", coordinator, {"phone": "0429876543"}).status_code == 403
    changed = _json(
        client, "patch", "/api/ngo/profile/", admin, {"phone": "0429876543", "website": "https://edhi.test"}
    )
    assert changed.status_code == 200 and changed.json()["phone"] == "0429876543"
    assert _json(client, "patch", "/api/ngo/profile/", admin, {"email": "not-an-email"}).status_code == 400
    # The verified identity is not editable here.
    _json(client, "patch", "/api/ngo/profile/", admin, {"name": "Renamed", "registration_number": "X"})
    world.one.ngo.refresh_from_db()
    assert world.one.ngo.name == "Edhi Response"


def test_dashboard_fills_the_frontend_summary(client, world):
    sos(client, world.unenrolled_auth())
    body = client.get("/api/ngo/dashboard/", **world.ngo_one()).json()
    assert body["emergencies"]["incoming"] == 1
    assert body["ambulances"]["available"] == 1
    assert set(body["summary"]) == {
        "active_programs",
        "registered_beneficiaries",
        "reports_available",
        "unread_messages",
    }
    assert "phase_10b" not in body
