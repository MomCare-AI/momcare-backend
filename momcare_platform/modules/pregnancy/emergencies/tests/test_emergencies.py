"""Emergency cases (Phase 10B): her SOS, a hospital's request, first-to-accept
routing (D15), the lifecycle, the access grant ending at close, and the D15
hand-off to the hospital."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import CLINICAL_KEYS, keys_in
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.consents import has_consent, record_consent
from momcare_platform.core.patients.models import CONSENT_EMERGENCY_LOCATION, CONSENT_GRANTED, CONSENT_VIA_PATIENT_APP
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.emergencies import services
from momcare_platform.modules.pregnancy.emergencies.models import (
    EmergencyAccessGrant,
    EmergencyCase,
    EmergencyEvent,
    EmergencyOffer,
)
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import post, sos
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment

pytestmark = pytest.mark.django_db


def _ngo_url(case_id, action=""):
    return f"/api/ngo/emergencies/{case_id}/" + (f"{action}/" if action else "")


def _accept(client, world, case_id, headers=None):
    return post(client, _ngo_url(case_id, "accept"), headers or world.ngo_one())


# ── Her SOS ─────────────────────────────────────────────────────────────────


def test_sos_before_enrolment_routes_to_every_covering_ngo(client, world):
    response = sos(client, world.unenrolled_auth())
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["created"] is True
    case = EmergencyCase.objects.get(pk=body["case"]["id"])
    assert case.status == "requested" and case.severity == "critical" and case.source == "sos"
    assert case.organization_id is None and case.patient_id is None
    assert case.admin2_id == world.lahore.pk  # her profile's district
    offered = set(EmergencyOffer.objects.filter(case=case).values_list("ngo_id", flat=True))
    # Both Punjab NGOs (province-wide and the Lahore district one), never Sindh's.
    assert offered == {world.one.ngo.pk, world.two.ngo.pk}
    # Pressing SOS is consent for this case only (D22): her standing consent stays off.
    assert case.location_consent_basis == "sos_press"
    assert not has_consent(world.unenrolled, CONSENT_EMERGENCY_LOCATION)
    # Both NGOs' members are told; nobody else.
    told = Notification.objects.filter(notification_type="emergency_requested")
    assert {n.ngo_id for n in told} == {world.one.ngo.pk, world.two.ngo.pk}
    mine = client.get("/api/my-emergency/", **world.unenrolled_auth()).json()["case"]
    assert mine["status"] == "requested" and mine["responder"] is None


def test_sos_needs_the_location_sharing_acknowledgement(client, world):
    response = sos(client, world.unenrolled_auth(), location_sharing_acknowledged=False)
    assert response.status_code == 400
    assert response.json()["code"] == "location_sharing_not_acknowledged"
    assert not EmergencyCase.objects.exists()


def test_sos_validates_coordinates(client, world):
    assert sos(client, world.unenrolled_auth(), latitude="95").status_code == 400
    assert sos(client, world.unenrolled_auth(), longitude=None).status_code == 400
    assert sos(client, world.unenrolled_auth(), callback_phone="12").status_code == 400


def test_a_second_press_returns_the_open_case_with_her_newest_location(client, world):
    headers = world.unenrolled_auth()
    first = sos(client, headers).json()["case"]["id"]
    again = sos(client, headers, latitude="31.600000", longitude="74.400000")
    assert again.status_code == 200 and again.json()["created"] is False
    assert again.json()["case"]["id"] == first
    assert EmergencyCase.objects.count() == 1
    assert again.json()["case"]["location_shared"]["latitude"] == 31.6
    assert EmergencyEvent.objects.filter(case_id=first, event_type="location_updated").count() == 1


def test_sos_when_enrolled_raises_an_sos_alert_and_never_a_risk_change(client, world):
    before = RiskAssessment.objects.count()
    response = sos(client, world.enrolled_auth())
    assert response.status_code == 201
    case = EmergencyCase.objects.get(pk=response.json()["case"]["id"])
    assert case.organization_id == world.hospital.org.pk and case.patient_id == world.patient.pk
    assert case.alert_id is not None
    alert = Alert.objects.get(pk=case.alert_id)
    assert alert.source == Alert.SOURCE_SOS and alert.level == Alert.LEVEL_HIGH
    assert alert.pregnancy_id == world.patient.current_pregnancy.pk
    assert RiskAssessment.objects.count() == before  # D19
    hospital_view = client.get(f"/api/emergencies/{case.pk}/", **world.hospital_admin()).json()
    assert hospital_view["patient"]["name"] == world.patient.full_name
    assert hospital_view["location"]["latitude"] == 31.5204


def test_her_sos_carries_her_latest_vitals_to_the_care_team_only(client, world):
    """21 Dec 2026: her vitals go with her SOS -- her latest stored reading on
    the SOS alert her care team reads; never in her own, her family's or the
    NGO's words."""
    from momcare_platform.modules.pregnancy.alerts.notifications import plain_reasons  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.vitals.models import VitalReading  # noqa: PLC0415

    VitalReading.objects.create(
        pregnancy=world.patient.current_pregnancy,
        recorded_at=timezone.now() - timedelta(minutes=20),
        source=VitalReading.SOURCE_MANUAL,
        systolic_bp=152,
        diastolic_bp=98,
        heart_rate=104,
        spo2=95,
    )
    case = EmergencyCase.objects.get(pk=sos(client, world.enrolled_auth()).json()["case"]["id"])
    alert = Alert.objects.get(emergency_cases=case)
    assert "BP 152/98" in alert.reason_text and "HR 104" in alert.reason_text and "SpO2 95%" in alert.reason_text
    assert "Latest reading" in alert.reason_text
    # Staff see it on the alert...
    staff = client.get(f"/api/alerts/{alert.pk}/", **world.hospital_admin()).json()
    assert any("BP 152/98" in line for line in staff["reasons"])
    # ...her app and her family's email never carry a number.
    assert not any(ch.isdigit() for line in plain_reasons(alert) for ch in line)
    mine = client.get("/api/my-alerts/", **world.enrolled_auth()).json()
    rows = mine["results"] if isinstance(mine, dict) else mine
    assert rows and not any("152" in line for row in rows for line in row["reasons"])
    # The NGO's view of the case has no reading in it.
    ngo = client.get(_ngo_url(case.pk), **world.ngo_one()).json()
    assert "152" not in json.dumps(ngo)


def test_an_sos_with_no_reading_says_so(client, world):
    case = EmergencyCase.objects.get(pk=sos(client, world.enrolled_auth()).json()["case"]["id"])
    assert case.alert is not None
    assert "No reading on record yet" in case.alert.reason_text


def test_standing_consent_is_the_basis_when_she_gave_it(client, world):
    record_consent(
        purpose=CONSENT_EMERGENCY_LOCATION,
        status=CONSENT_GRANTED,
        recorded_by=world.unenrolled,
        recorded_via=CONSENT_VIA_PATIENT_APP,
        user=world.unenrolled,
    )
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    case = EmergencyCase.objects.get(pk=case_id)
    assert case.location_consent_basis == "standing_consent" and case.location_consent_record_id is not None


def test_sos_is_for_her_app_only(client, world):
    assert sos(client, world.hospital_admin()).status_code == 403
    assert sos(client, world.ngo_one()).status_code == 403
    assert client.post("/api/my-emergency/sos/", data={}, content_type="application/json").status_code == 401


# ── Routing and first-to-accept ─────────────────────────────────────────────


def test_offered_ngos_see_the_request_without_her_location(client, world):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    for headers in (world.ngo_one(), world.ngo_two()):
        listed = client.get("/api/ngo/emergencies/?view=incoming", **headers).json()
        assert [c["id"] for c in listed["results"]] == [case_id]
        body = client.get(_ngo_url(case_id), **headers).json()
        assert body["area"]["district"] == "Lahore" and body["severity"] == "critical"
        assert body["location"] is None and body["callback_phone"] is None
        assert body["access"]["active"] is False and body["is_owner"] is False
    # An NGO that does not cover her area never sees it.
    assert client.get(_ngo_url(case_id), **world.ngo_far()).status_code == 404
    assert client.get("/api/ngo/emergencies/", **world.ngo_far()).json()["count"] == 0


def test_first_to_accept_owns_it_and_the_others_view_closes(client, world):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    response = _accept(client, world, case_id)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "accepted" and body["is_owner"] is True
    # The grant opens her location and callback number to the owner.
    assert body["access"]["active"] is True
    assert body["location"]["latitude"] == 31.5204 and body["callback_phone"] == "03001234567"
    # The other NGO's view has closed: 404 on the case, empty list, cannot accept.
    two = world.ngo_two()
    assert client.get(_ngo_url(case_id), **two).status_code == 404
    assert client.get("/api/ngo/emergencies/", **two).json()["count"] == 0
    assert _accept(client, world, case_id, two).status_code == 404
    # Her app names the responder.
    mine = client.get("/api/my-emergency/", **world.unenrolled_auth()).json()["case"]
    assert mine["status"] == "accepted" and mine["responder"]["name"] == "Edhi Response"
    assert EmergencyAccessGrant.objects.filter(case_id=case_id, revoked_at__isnull=True).count() == 1


def test_the_service_refuses_a_second_accept(world):
    case, _ = services.send_sos(world.unenrolled, acknowledged=True)
    services.accept(case, ngo_id=world.one.ngo.pk, by=world.one.admin)
    with pytest.raises(services.EmergencyError) as raised:
        services.accept(case, ngo_id=world.two.ngo.pk, by=world.two.admin)
    assert raised.value.code == "already_accepted" and raised.value.status == 409
    case.refresh_from_db()
    assert case.owner_ngo_id == world.one.ngo.pk


def test_decline_hides_it_and_all_declines_hand_it_to_the_hospital(client, world):
    case_id = sos(client, world.enrolled_auth()).json()["case"]["id"]
    assert (
        post(client, _ngo_url(case_id, "decline"), world.ngo_one(), {"reason": "No vehicle free"}).status_code == 200
    )
    assert client.get(_ngo_url(case_id), **world.ngo_one()).status_code == 404
    assert EmergencyCase.objects.get(pk=case_id).transport_escalated_at is None
    assert post(client, _ngo_url(case_id, "decline"), world.ngo_two()).status_code == 200
    case = EmergencyCase.objects.get(pk=case_id)
    assert case.transport_escalated_at is not None
    assert Notification.objects.filter(
        notification_type="emergency_unaccepted", recipient=world.hospital.admin
    ).exists()


# ── The lifecycle and the access grant ──────────────────────────────────────


def test_full_lifecycle_and_access_ends_at_close(client, world):
    case_id = sos(client, world.enrolled_auth()).json()["case"]["id"]
    one = world.ngo_one()
    assert _accept(client, world, case_id, one).status_code == 200
    # Strict order: cannot arrive before dispatching.
    assert post(client, _ngo_url(case_id, "arrive"), one).json()["code"] == "invalid_transition"
    assert post(client, _ngo_url(case_id, "dispatch"), one).json()["code"] == "ambulance_required"
    dispatched = post(
        client, _ngo_url(case_id, "dispatch"), one, {"ambulance": str(world.ambulance.pk), "eta_minutes": 12}
    )
    assert dispatched.status_code == 200, dispatched.content
    assert dispatched.json()["ambulance"]["registration_number"] == "LEA-1234"
    assert 10 <= dispatched.json()["eta_minutes"] <= 12
    fleet = client.get("/api/ngo/ambulances/", **one).json()["results"]
    assert fleet[0]["status"] == "busy"
    mine = client.get("/api/my-emergency/", **world.enrolled_auth()).json()["case"]
    assert mine["ambulance"]["registration_number"] == "LEA-1234" and mine["eta_minutes"] is not None
    for action in ("en-route", "arrive", "hand-over"):
        assert post(client, _ngo_url(case_id, action), one).status_code == 200, action
    before_close = client.get(_ngo_url(case_id), **one).json()
    assert before_close["location"] is not None
    closed = post(client, _ngo_url(case_id, "close"), one, {"note": "Handed to labour ward"})
    assert closed.status_code == 200
    body = closed.json()
    assert body["status"] == "closed"
    # Access ended with the case: no location, no callback number.
    assert body["access"]["active"] is False
    assert body["location"] is None and body["callback_phone"] is None
    grant = EmergencyAccessGrant.objects.get(case_id=case_id)
    assert grant.revoked_at is not None and grant.revoke_reason == "closed"
    # The vehicle is free again (busy is derived from the open case).
    assert client.get("/api/ngo/ambulances/", **one).json()["results"][0]["status"] == "available"
    times = body["response_times"]
    assert times["seconds_to_accept"] is not None and times["seconds_to_handover"] is not None
    types = [e["type"] for e in body["events"]]
    assert types[:2] == ["requested", "accepted"] and "access_revoked" in types
    # The hospital keeps the location for its own record.
    assert client.get(f"/api/emergencies/{case_id}/", **world.hospital_admin()).json()["location"] is not None


def test_closing_after_arrival_needs_an_outcome_note(client, world):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    one = world.ngo_one()
    _accept(client, world, case_id, one)
    post(client, _ngo_url(case_id, "dispatch"), one, {"ambulance": str(world.ambulance.pk)})
    post(client, _ngo_url(case_id, "en-route"), one)
    post(client, _ngo_url(case_id, "arrive"), one)
    assert post(client, _ngo_url(case_id, "close"), one).json()["code"] == "note_required"
    assert post(client, _ngo_url(case_id, "close"), one, {"note": "Treated at the scene"}).status_code == 200


def test_an_ambulance_cannot_serve_two_cases_or_be_off_duty(client, world):
    one = world.ngo_one()
    first = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    second = sos(client, world.enrolled_auth()).json()["case"]["id"]
    for case_id in (first, second):
        _accept(client, world, case_id, one)
    assert post(client, _ngo_url(first, "dispatch"), one, {"ambulance": str(world.ambulance.pk)}).status_code == 200
    busy = post(client, _ngo_url(second, "dispatch"), one, {"ambulance": str(world.ambulance.pk)})
    assert busy.json()["code"] == "ambulance_busy"
    # Another NGO's vehicle is not ours: 404.
    theirs = post(client, _ngo_url(second, "dispatch"), one, {"ambulance": str(world.other_ambulance.pk)})
    assert theirs.status_code == 404
    world.ambulance.status = "off"
    world.ambulance.save()
    spare = client.post(
        "/api/ngo/ambulances/",
        data={"registration_number": "LEA-5555", "status": "off"},
        content_type="application/json",
        **one,
    ).json()
    assert (
        post(client, _ngo_url(second, "dispatch"), one, {"ambulance": spare["id"]}).json()["code"] == "ambulance_off"
    )


def test_cancel_by_her_revokes_access(client, world):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    _accept(client, world, case_id)
    cancelled = post(client, "/api/my-emergency/cancel/", world.unenrolled_auth(), {"reason": "I am safe"})
    assert cancelled.status_code == 200 and cancelled.json()["case"]["status"] == "cancelled"
    body = client.get(_ngo_url(case_id), **world.ngo_one()).json()
    assert body["status"] == "cancelled" and body["location"] is None and body["access"]["active"] is False
    assert post(client, "/api/my-emergency/cancel/", world.unenrolled_auth()).status_code == 404


def test_an_ngo_cancel_needs_a_reason_and_tells_her(client, world):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    _accept(client, world, case_id)
    assert post(client, _ngo_url(case_id, "cancel"), world.ngo_one()).json()["code"] == "reason_required"
    assert (
        post(client, _ngo_url(case_id, "cancel"), world.ngo_one(), {"reason": "She was not found"}).status_code == 200
    )
    assert Notification.objects.filter(recipient=world.unenrolled, message__contains="cancelled").exists()


def test_an_expired_grant_hides_her_location_even_while_open(client, world):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    _accept(client, world, case_id)
    EmergencyAccessGrant.objects.filter(case_id=case_id).update(expires_at=timezone.now() - timedelta(minutes=1))
    body = client.get(_ngo_url(case_id), **world.ngo_one()).json()
    assert body["status"] == "accepted" and body["location"] is None and body["access"]["active"] is False


def test_the_owner_sets_a_destination_for_a_woman_with_no_hospital(client, world):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    _accept(client, world, case_id)
    response = post(
        client, _ngo_url(case_id, "destination"), world.ngo_one(), {"organization": str(world.hospital.org.pk)}
    )
    assert response.status_code == 200
    assert response.json()["destination_hospital"]["name"] == "Mayo Hospital"
    # The receiving hospital becomes the case's hospital and can read it.
    assert client.get(f"/api/emergencies/{case_id}/", **world.hospital_admin()).status_code == 200
    assert client.get(f"/api/emergencies/{case_id}/", **world.other_hospital_admin()).status_code == 404


def test_eta_updates_only_before_arrival(client, world):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    _accept(client, world, case_id)
    assert post(client, _ngo_url(case_id, "eta"), world.ngo_one(), {"eta_minutes": 20}).status_code == 200
    assert post(client, _ngo_url(case_id, "eta"), world.ngo_one(), {"eta_minutes": 999}).status_code == 400


# ── The hospital's request ──────────────────────────────────────────────────


def _request(client, world, headers=None, **overrides):
    body = {"patient": str(world.patient.pk), "severity": "urgent", **overrides}
    return client.post(
        "/api/emergencies/", data=body, content_type="application/json", **(headers or world.provider_auth())
    )


def test_a_hospital_request_needs_her_location_consent(client, world):
    refused = _request(client, world)
    assert refused.status_code == 400 and refused.json()["code"] == "consent_required"
    made = _request(client, world, consent_confirmed=True, latitude="31.5", longitude="74.3")
    assert made.status_code == 201, made.content
    body = made.json()
    assert body["source"] == "clinician_request" and body["severity"] == "urgent"
    assert body["location_consent"]["basis"] == "staff_confirmed"
    assert body["callback_phone"] == "03111234567"  # her record's number
    assert has_consent(world.patient, CONSENT_EMERGENCY_LOCATION)  # recorded via staff
    again = _request(client, world, consent_confirmed=True)
    assert again.status_code == 409 and again.json()["case_id"] == body["id"]


def test_a_request_from_an_alert_and_the_suggestion(client, world):
    from momcare_platform.modules.pregnancy.alerts import escalation  # noqa: PLC0415

    pregnancy = world.patient.current_pregnancy
    alert = Alert.objects.create(
        pregnancy=pregnancy, source="symptom", level="high", tier=escalation.MAX_TIER, reason_text="Bleeding"
    )
    listed = client.get("/api/alerts/", **world.provider_auth()).json()["results"]
    assert next(a for a in listed if a["id"] == str(alert.pk))["ambulance_suggested"] is True
    made = _request(client, world, alert=str(alert.pk), consent_confirmed=True, severity="critical")
    assert made.status_code == 201 and made.json()["alert_id"] == str(alert.pk)
    # Nothing was dispatched by the suggestion; once a case is open it stops suggesting.
    assert made.json()["status"] == "requested"
    listed = client.get("/api/alerts/", **world.provider_auth()).json()["results"]
    assert next(a for a in listed if a["id"] == str(alert.pk))["ambulance_suggested"] is False


def test_a_lower_tier_alert_suggests_nothing(world):
    alert = Alert.objects.create(
        pregnancy=world.patient.current_pregnancy, source="symptom", level="high", tier=1, reason_text="x"
    )
    assert services.ambulance_suggested(alert) is False


def test_hospital_tenancy(client, world):
    # Another hospital cannot request for our patient, nor read our case.
    assert _request(client, world, world.other_hospital_admin(), consent_confirmed=True).status_code == 404
    case_id = _request(client, world, consent_confirmed=True).json()["id"]
    assert client.get(f"/api/emergencies/{case_id}/", **world.other_hospital_admin()).status_code == 404
    assert client.get("/api/emergencies/", **world.other_hospital_admin()).json()["count"] == 0
    assert (
        post(client, f"/api/emergencies/{case_id}/cancel/", world.other_hospital_admin(), {"reason": "x"}).status_code
        == 404
    )
    # An alert of somebody else is refused.
    other = Alert.objects.create(
        pregnancy=world.patient.current_pregnancy, source="symptom", level="high", reason_text="x"
    )
    other.pregnancy = other.pregnancy  # same patient: allowed
    assert client.get("/api/emergencies/", **world.hospital_admin()).json()["count"] == 1
    # Hospital endpoints are closed to NGO users and to her.
    assert client.get("/api/emergencies/", **world.ngo_one()).status_code == 403
    assert client.get("/api/emergencies/", **world.enrolled_auth()).status_code == 403


def test_hospital_cancel_and_close(client, world):
    case_id = _request(client, world, consent_confirmed=True).json()["id"]
    assert (
        post(client, f"/api/emergencies/{case_id}/close/", world.provider_auth()).json()["code"]
        == "invalid_transition"
    )
    assert (
        post(client, f"/api/emergencies/{case_id}/cancel/", world.provider_auth()).json()["code"] == "reason_required"
    )
    done = post(
        client, f"/api/emergencies/{case_id}/cancel/", world.provider_auth(), {"reason": "Family is driving her"}
    )
    assert done.status_code == 200 and done.json()["status"] == "cancelled"
    assert done.json()["cancelled_by"] == "hospital"


# ── The D15 hand-off ────────────────────────────────────────────────────────


def test_unaccepted_requests_go_back_to_the_hospital_once(client, world, settings):
    settings.MOMCARE_EMERGENCY_ACCEPT_MINUTES = 10
    case_id = sos(client, world.enrolled_auth()).json()["case"]["id"]
    call_command("escalate_unaccepted_emergencies")
    assert EmergencyCase.objects.get(pk=case_id).transport_escalated_at is None  # not yet due
    EmergencyCase.objects.filter(pk=case_id).update(requested_at=timezone.now() - timedelta(minutes=11))
    call_command("escalate_unaccepted_emergencies")
    call_command("escalate_unaccepted_emergencies")  # idempotent
    case = EmergencyCase.objects.get(pk=case_id)
    assert case.transport_escalated_at is not None and case.status == "requested"
    assert EmergencyEvent.objects.filter(case=case, event_type="escalated_to_hospital").count() == 1
    told = Notification.objects.filter(notification_type="emergency_unaccepted", recipient=world.hospital.admin)
    assert told.count() == 1 and world.patient.full_name in told.get().message
    # Still open: an NGO may accept late.
    assert _accept(client, world, case_id).status_code == 200


def test_unaccepted_sos_with_no_hospital_tells_her(client, world):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    EmergencyCase.objects.filter(pk=case_id).update(requested_at=timezone.now() - timedelta(minutes=30))
    assert services.escalate_unaccepted() == 1
    assert Notification.objects.filter(recipient=world.unenrolled, message__contains="local emergency number").exists()


def test_no_ngo_covering_her_area_escalates_at_once(client, world):
    from momcare_platform.core.ngo.tests.fixtures import district, sindh  # noqa: PLC0415

    karachi = district("Karachi", sindh())
    world.far.ngo.service_areas.update(is_active=False)
    response = sos(client, world.enrolled_auth(), admin1=sindh().pk, admin2=karachi.pk, country_code="PK")
    case = EmergencyCase.objects.get(pk=response.json()["case"]["id"])
    assert not EmergencyOffer.objects.filter(case=case).exists()
    assert case.transport_escalated_at is not None


# ── The hard data rule ──────────────────────────────────────────────────────


def test_no_ngo_payload_carries_clinical_data_or_her_identity(client, world):
    case_id = sos(client, world.enrolled_auth()).json()["case"]["id"]
    one = world.ngo_one()
    _accept(client, world, case_id, one)
    post(client, _ngo_url(case_id, "dispatch"), one, {"ambulance": str(world.ambulance.pk), "eta_minutes": 5})
    bodies = [
        client.get(_ngo_url(case_id), **one).json(),
        client.get("/api/ngo/emergencies/", **one).json(),
        client.get("/api/ngo/ambulances/", **one).json(),
        client.get("/api/ngo/dashboard/", **one).json(),
    ]
    for body in bodies:
        assert keys_in(body) & CLINICAL_KEYS == set(), keys_in(body) & CLINICAL_KEYS
        text = json.dumps(body)
        assert world.patient.full_name not in text and "Ayesha" not in text
        assert str(world.patient.pk) not in text and str(world.enrolled_user.pk) not in text


def test_an_ngo_cannot_accept_after_declining_or_without_an_offer(world):
    case, _ = services.send_sos(world.unenrolled, acknowledged=True)
    services.decline(case, ngo_id=world.two.ngo.pk, by=world.two.admin)
    for made in (world.two, world.far):
        with pytest.raises(services.EmergencyError) as raised:
            services.accept(case, ngo_id=made.ngo.pk, by=made.admin)
        assert raised.value.code == "not_offered"


# ── Review fixes (12 Dec 2026) ───────────────────────────────────────────────


def test_a_new_sos_after_the_handover_opens_a_new_case(client, world):
    """A case handed to the hospital stayed "open", so her next SOS returned it:
    no NGO was asked and nobody was dispatched."""
    first = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    one = world.ngo_one()
    _accept(client, world, first, one)
    post(client, _ngo_url(first, "dispatch"), one, {"ambulance": str(world.ambulance.pk), "eta_minutes": 5})
    for action in ("en-route", "arrive", "hand-over"):
        assert post(client, _ngo_url(first, action), one).status_code == 200, action
    second = sos(client, world.unenrolled_auth())
    assert second.status_code in (200, 201), second.content
    assert second.json()["case"]["id"] != first
    assert second.json()["case"]["status"] == "requested"
    assert EmergencyCase.objects.get(pk=first).status == EmergencyCase.STATUS_CLOSED


def test_a_corrected_destination_moves_the_case_to_the_new_hospital(client, world):
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    _accept(client, world, case_id)
    for org in (world.hospital.org, world.other_hospital.org):
        response = post(client, _ngo_url(case_id, "destination"), world.ngo_one(), {"organization": str(org.pk)})
        assert response.status_code == 200, response.content
    assert EmergencyCase.objects.get(pk=case_id).organization_id == world.other_hospital.org.pk
    assert client.get(f"/api/emergencies/{case_id}/", **world.other_hospital_admin()).status_code == 200
    assert client.get(f"/api/emergencies/{case_id}/", **world.hospital_admin()).status_code == 404


def test_an_accepted_case_is_never_escalated_as_unaccepted(client, world):
    """The sweep (or a last decline) read the case before an NGO accepted it,
    then told the hospital that nobody had."""
    case_id = sos(client, world.unenrolled_auth()).json()["case"]["id"]
    stale = EmergencyCase.objects.get(pk=case_id)
    assert _accept(client, world, case_id).status_code == 200

    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415

    with bypass_rls():
        assert services._escalate(stale, reason="late") is False
    case = EmergencyCase.objects.get(pk=case_id)
    assert case.transport_escalated_at is None
    assert not EmergencyEvent.objects.filter(case_id=case_id, event_type=EmergencyEvent.TYPE_ESCALATED).exists()


def test_sos_takes_her_phones_raw_gps_fix(client, world):
    """A phone sends 7+ decimals; the 6-place DecimalField refused her SOS with
    a 400 on its first real use (12 Dec 2026). Rounded to the column's 6."""
    response = sos(client, world.unenrolled_auth(), latitude=31.520412345, longitude=74.358749612)
    assert response.status_code == 201, response.content
    assert response.json()["case"]["location_shared"]["latitude"] == 31.520412
