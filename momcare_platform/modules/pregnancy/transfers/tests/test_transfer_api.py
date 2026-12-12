"""Phase 11: the transfer request flow, minimal disclosure, the move itself.

Run on the ordinary test role (which bypasses RLS), so these prove the
application layer: scoping, permissions, what each side is shown, and what
the acceptance transaction changes. ``test_transfer_rls.py`` proves the same
boundaries inside Postgres under a NOBYPASSRLS role.
"""

from __future__ import annotations

import json

from django.utils import timezone

from momcare_platform.core.ai.models import AISummary
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.models import EmergencyContact, Patient, PatientConsent
from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent
from momcare_platform.modules.pregnancy.appointments.models import Appointment
from momcare_platform.modules.pregnancy.guidance.models import PatientInstruction
from momcare_platform.modules.pregnancy.symptoms.models import SymptomReport
from momcare_platform.modules.pregnancy.transfers.models import (
    PatientTransfer,
    PatientTransferEvent,
    TransferredPatientSnapshot,
    TransferSnapshotItem,
)
from momcare_platform.modules.pregnancy.transfers.tests.conftest import post, request_body
from momcare_platform.modules.pregnancy.vitals.models import DataBound, Device

# Keys that would mean clinical data reached the receiver before acceptance.
CLINICAL_KEYS = {
    "pregnancy",
    "pregnancies",
    "readings",
    "risk",
    "alerts",
    "edd",
    "lmp",
    "gestational_age",
    "events_data",
}


def _walk_keys(value) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, inner in value.items():
            keys.add(key)
            keys |= _walk_keys(inner)
    elif isinstance(value, list):
        for inner in value:
            keys |= _walk_keys(inner)
    return keys


# ── Request ──────────────────────────────────────────────────────────────────


def test_sender_requests_and_receiver_sees_only_her_identity(world, client, requested):
    assert requested["status"] == "requested"
    assert requested["direction"] == "outgoing"
    assert requested["patient_id"] == str(world.patient.id)
    assert [e["kind"] for e in requested["events"]] == ["requested"]

    incoming = client.get("/api/patient-transfers/incoming/", **world.receiver_auth).json()
    assert incoming["count"] == 1
    row = incoming["results"][0]
    assert row["direction"] == "incoming"
    assert row["patient_id"] is None  # not hers to look up yet
    assert row["patient_summary"] == {
        "first_name": "Ayesha",
        "last_name": "Khan",
        "date_of_birth": "1996-04-12",
        "national_id_masked": "*********5671",
        "city": world.patient.city,
    }
    assert row["reason"] == "higher_level_care"
    assert row["can_accept"] and row["can_decline"] and not row["can_cancel"]
    assert row["summary"] == {}

    detail = client.get(f"/api/patient-transfers/{requested['id']}/", **world.receiver_auth).json()
    assert not (_walk_keys(detail) & CLINICAL_KEYS), _walk_keys(detail) & CLINICAL_KEYS
    assert "snapshot_id" not in detail

    # No clinical data through any other door either, before acceptance.
    assert client.get(f"/api/patients/{world.patient.id}/", **world.receiver_auth).status_code == 404
    assert client.get(f"/api/pregnancies/{world.pregnancy.id}/readings/", **world.receiver_auth).status_code == 404
    assert client.get("/api/transferred-patients/", **world.receiver_auth).json()["count"] == 0

    # The receiver's deciders were told; the sender's own outgoing list has it.
    assert Notification.objects.filter(
        recipient=world.receiver.admin, notification_type=Notification.TYPE_TRANSFER_REQUESTED
    ).exists()
    assert Notification.objects.filter(
        recipient=world.r_care_manager, notification_type=Notification.TYPE_TRANSFER_REQUESTED
    ).exists()
    assert client.get("/api/patient-transfers/outgoing/", **world.sender_auth).json()["count"] == 1
    assert client.get("/api/patient-transfers/incoming/", **world.sender_auth).json()["count"] == 0


def test_a_third_hospital_and_clinicians_cannot_reach_a_transfer(world, client, requested):
    url = f"/api/patient-transfers/{requested['id']}/"
    assert client.get(url, **world.bystander_auth).status_code == 404
    assert client.get("/api/patient-transfers/incoming/", **world.bystander_auth).json()["count"] == 0
    assert post(client, url + "accept/", world.bystander_auth).status_code == 404
    # A provider or nurse does not run transfers (governance), at either side.
    assert client.get(url, **world.provider_auth).status_code == 403
    assert post(client, url + "accept/", world.r_provider_auth).status_code == 403
    assert post(client, "/api/patient-transfers/", world.provider_auth, request_body(world)).status_code == 403
    # Each side acts only as itself: the sender cannot accept or decline, the
    # receiver cannot cancel -- "not found" for that action, not "forbidden".
    assert post(client, url + "accept/", world.sender_auth).status_code == 404
    assert post(client, url + "decline/", world.sender_auth, {"reason": "x"}).status_code == 404
    assert post(client, url + "cancel/", world.receiver_auth).status_code == 404
    # The patient app has no door here.
    assert client.get(url, **world.mother_auth).status_code == 403


def test_request_validation(world, client, make_hospital):
    url = "/api/patient-transfers/"
    same = post(client, url, world.sender_auth, request_body(world, to_organization=str(world.sender.org.id)))
    assert same.status_code == 400 and same.json()["code"] == "same_hospital"
    pending = make_hospital("Pending Hospital", status="pending")
    assert (
        post(client, url, world.sender_auth, request_body(world, to_organization=str(pending.org.id))).status_code
        == 404
    )
    bad_branch = post(client, url, world.sender_auth, request_body(world, to_location=str(world.patient.location_id)))
    assert bad_branch.status_code == 400 and bad_branch.json()["code"] == "bad_location"
    assert post(client, url, world.sender_auth, request_body(world, reason="because")).status_code == 400
    # Another hospital's patient is "not found", never "forbidden".
    assert post(client, url, world.bystander_auth, request_body(world)).status_code == 404
    first = post(client, url, world.sender_auth, request_body(world, to_location=str(world.r_branch.id)))
    assert first.status_code == 201
    assert first.json()["requested_location"]["name"] == "Receiver Maternity Wing"
    again = post(client, url, world.sender_auth, request_body(world, to_organization=str(world.bystander.org.id)))
    assert again.status_code == 409 and again.json()["code"] == "already_open"


def test_a_deactivated_patient_is_not_transferred(world, client):
    Patient.objects.filter(pk=world.patient.pk).update(is_active=False)
    response = post(client, "/api/patient-transfers/", world.sender_auth, request_body(world))
    assert response.status_code == 409 and response.json()["code"] == "inactive"


def test_location_scoped_care_manager_requests_only_for_her_branches(world, client, make_staff):
    from django.conf import settings  # noqa: PLC0415

    other_cm = make_staff(world.sender.org, settings.ROLE_CARE_MANAGER, "scm2@sender.test")
    from momcare_platform.core.locations.models import Location  # noqa: PLC0415

    other_cm.locations.add(
        Location.objects.create(organization=world.sender.org, name="Far Branch", location_manager=world.sender.admin)
    )
    from momcare_platform.modules.pregnancy.transfers.tests.conftest import post as _post  # noqa: PLC0415

    response = _post(client, "/api/patient-transfers/", _auth_for(client, other_cm.email), request_body(world))
    assert response.status_code == 404
    assert post(client, "/api/patient-transfers/", world.cm_auth, request_body(world)).status_code == 201


def _auth_for(client, email):
    from momcare_platform.conftest import DEFAULT_PASSWORD  # noqa: PLC0415

    response = client.post(
        "/api/auth/login/", data={"email": email, "password": DEFAULT_PASSWORD}, content_type="application/json"
    )
    return {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}


# ── Decline and cancel ───────────────────────────────────────────────────────


def test_decline_needs_a_reason_and_is_final(world, client, requested):
    url = f"/api/patient-transfers/{requested['id']}/"
    assert post(client, url + "decline/", world.r_cm_auth, {"reason": "  "}).status_code == 400
    declined = post(client, url + "decline/", world.r_cm_auth, {"reason": "No NICU bed this week."})
    assert declined.status_code == 200
    body = declined.json()
    assert body["status"] == "declined" and body["decline_reason"] == "No NICU bed this week."
    assert body["decided_by_name"]
    assert post(client, url + "accept/", world.receiver_auth).status_code == 409
    assert post(client, url + "cancel/", world.sender_auth).status_code == 409
    assert Notification.objects.filter(
        recipient=world.sender.admin, notification_type=Notification.TYPE_TRANSFER_UPDATED
    ).exists()
    # Nothing moved; she can be referred again.
    world.patient.refresh_from_db()
    assert world.patient.organization_id == world.sender.org.id
    assert post(client, "/api/patient-transfers/", world.sender_auth, request_body(world)).status_code == 201


def test_sender_cancels_while_requested(world, client, requested):
    url = f"/api/patient-transfers/{requested['id']}/"
    cancelled = post(client, url + "cancel/", world.sender_auth, {"reason": "Family chose to stay."})
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert post(client, url + "accept/", world.receiver_auth).status_code == 409
    kinds = [e["kind"] for e in client.get(url, **world.receiver_auth).json()["events"]]
    assert kinds == ["requested", "cancelled"]


# ── Acceptance: what moves ───────────────────────────────────────────────────


def test_accept_moves_her_record_and_hands_over_the_live_alert(world, client, completed):
    assert completed["status"] == "completed"
    assert completed["patient_id"] == str(world.patient.id)
    assert completed["final_location"]["name"] == "Receiver Maternity Wing"
    kinds = [e["kind"] for e in completed["events"]]
    assert kinds == [
        "requested",
        "accepted",
        "snapshot_written",
        "appointments_cancelled",
        # Phase 17 (design 4.2): her open tasks at the sender.
        "tasks_cancelled",
        "band_returned",
        "care_team_cleared",
        "record_moved",
        "alerts_rerouted",
        "account_moved",
        "patient_notified",
        "completed",
    ]
    receiver_id = world.receiver.org.id

    patient = Patient.objects.get(pk=world.patient.pk)
    assert patient.organization_id == receiver_id
    assert patient.location_id == world.r_branch.id
    assert patient.mrn == "RCV-0042"  # the receiver's numbering
    assert User.objects.get(pk=patient.user_id).organization_id == receiver_id

    pregnancy = patient.pregnancies.get()
    assert (pregnancy.provider_id, pregnancy.nurse_id, pregnancy.care_manager_id) == (None, None, None)

    # Every table with its own organization column followed her...
    for model, rows in (
        (PatientConsent, PatientConsent.objects.filter(patient=patient)),
        (EmergencyContact, EmergencyContact.objects.filter(patient=patient)),
        (MediaAsset, MediaAsset.objects.filter(patient=patient)),
        (SymptomReport, SymptomReport.objects.filter(patient=patient)),
        (PatientInstruction, PatientInstruction.objects.filter(patient=patient)),
        (DataBound, DataBound.objects.filter(patient=patient)),
    ):
        assert rows.exists(), model
        assert set(rows.values_list("organization_id", flat=True)) == {receiver_id}, model
    assert MediaAsset.objects.get(pk=world.document.pk).location_id == world.r_branch.id
    # ...but the sender's own organisation-level bound stays the sender's.
    world.org_bound.refresh_from_db()
    assert world.org_bound.organization_id == world.sender.org.id
    assert set(Notification.objects.filter(recipient=patient.user).values_list("organization_id", flat=True)) == {
        receiver_id
    }

    # The future visit at the sender is cancelled with a note; the past one stays.
    world.future.refresh_from_db()
    world.past.refresh_from_db()
    assert world.future.status == Appointment.STATUS_CANCELLED
    assert "transferred to Receiver Hospital" in world.future.cancel_reason
    assert world.past.status == Appointment.STATUS_COMPLETED

    # The sender's band is back on its shelf.
    band = Device.objects.get(pk=world.band.pk)
    assert band.assigned_pregnancy_id is None and band.status == Device.STATUS_RETURNED
    assert band.organization_id == world.sender.org.id

    # The live alert is the receiver's now: open, its ladder restarted, and the
    # receiver's clinical team told (her care team is empty, so tier 1 climbs).
    alert = Alert.objects.get(pregnancy=pregnancy, source="vitals")
    assert alert.is_live and alert.status == Alert.STATUS_OPEN
    assert alert.ladder_started_at is not None
    transferred = AlertEvent.objects.get(alert=alert, kind=AlertEvent.KIND_TRANSFERRED)
    assert "Sender Hospital" in transferred.detail and "Receiver Hospital" in transferred.detail
    # Tier 1 (her assigned doctor) is empty after the transfer, so the alert
    # climbs at once to the receiver's clinical team -- never the sender's.
    assert alert.tier == 2
    alert_types = (Notification.TYPE_ALERT_RAISED, Notification.TYPE_ALERT_ESCALATED)
    assert Notification.objects.filter(
        recipient=world.r_provider, notification_type__in=alert_types, related_object_id=alert.id
    ).exists()
    assert not Notification.objects.filter(
        recipient=world.provider, notification_type__in=alert_types, created_at__gte=alert.ladder_started_at
    ).exists()

    # She is told in her app, and the requester at the sender hears the answer.
    assert Notification.objects.filter(
        recipient=patient.user, notification_type=Notification.TYPE_HOSPITAL_CHANGED
    ).exists()
    assert Notification.objects.filter(
        recipient=world.sender.admin, notification_type=Notification.TYPE_TRANSFER_UPDATED
    ).exists()

    # The sender's frozen copy.
    snapshot = TransferredPatientSnapshot.objects.get(transfer_id=completed["id"])
    assert snapshot.organization_id == world.sender.org.id
    assert snapshot.reading_count == 1
    assert snapshot.data["patient"]["mrn"] == "SND-0001"
    assert snapshot.data["pregnancies"][0]["care_team"]["provider"]
    assert snapshot.data["documents"][0]["file_available"] is False
    assert TransferSnapshotItem.objects.filter(snapshot=snapshot).count() == 1


def test_receiver_sees_everything_through_the_ordinary_endpoints(world, client, completed):
    auth = world.receiver_auth
    pid, prid = world.patient.id, world.pregnancy.id
    assert client.get(f"/api/patients/{pid}/", **auth).status_code == 200
    readings = client.get(f"/api/pregnancies/{prid}/readings/", **auth)
    assert readings.status_code == 200 and readings.json()["count"] == 1
    assert client.get(f"/api/pregnancies/{prid}/risk/", **auth).status_code == 200
    alerts = client.get("/api/alerts/", **auth).json()
    assert any(a["patient_id"] == str(pid) for a in alerts["results"])
    documents = client.get(f"/api/documents/?patient={pid}", **auth)
    assert documents.status_code == 200 and documents.json()["count"] == 1
    assert client.get(f"/api/symptom-reports/?patient={pid}", **auth).json()["count"] == 1
    patients = client.get("/api/patients/", **auth).json()
    assert str(pid) in [p["id"] for p in patients["results"]]
    # The sender's patient list no longer has her; its history copy does.
    assert str(pid) not in [p["id"] for p in client.get("/api/patients/", **world.sender_auth).json()["results"]]
    assert client.get(f"/api/patients/{pid}/", **world.sender_auth).status_code == 404


def test_her_app_follows_her(world, client, completed):
    body = client.get("/api/my-hospital/", **world.mother_auth).json()
    assert body["enrolled"] is True
    assert body["hospital"]["name"] == "Receiver Hospital"
    assert body["location"]["name"] == "Receiver Maternity Wing"
    assert body["transferred_from"]["hospital_name"] == "Sender Hospital"


def test_my_hospital_before_enrolment_and_without_transfer(world, client, make_staff):
    body = client.get("/api/my-hospital/", **world.mother_auth).json()
    assert body["hospital"]["name"] == "Sender Hospital" and body["transferred_from"] is None
    assert client.get("/api/my-hospital/", **world.sender_auth).status_code == 403


def test_sender_history_is_read_only_and_frozen(world, client, completed):
    listing = client.get("/api/transferred-patients/", **world.sender_auth).json()
    assert listing["count"] == 1
    row = listing["results"][0]
    assert row["badge"] == "transferred_out" and row["read_only"] is True
    assert row["transferred_to_name"] == "Receiver Hospital"
    assert row["mrn"] == "SND-0001"
    detail = client.get(f"/api/transferred-patients/{row['id']}/", **world.sender_auth).json()
    assert detail["record"]["risk_summary"]["by_final_level"]["high"] == 1
    assert detail["record"]["alerts"][0]["level"] == "high"
    assert len(detail["record"]["appointments"]) == 2

    # A reading after the transfer reaches the receiver, never the copy.
    from momcare_platform.modules.pregnancy.transfers.tests.conftest import record_reading  # noqa: PLC0415

    record_reading(world.pregnancy, minutes_ago=0, systolic_bp=118, diastolic_bp=76, heart_rate=80)
    readings = client.get(f"/api/transferred-patients/{row['id']}/readings/", **world.sender_auth).json()
    assert readings["count"] == 1
    assert client.get(f"/api/pregnancies/{world.pregnancy.id}/readings/", **world.receiver_auth).json()["count"] == 2

    # Nobody else's history: other hospitals 404; no write verbs.
    url = f"/api/transferred-patients/{row['id']}/"
    assert client.get(url, **world.receiver_auth).status_code == 404
    assert client.get(url, **world.bystander_auth).status_code == 404
    assert client.patch(url, data={}, content_type="application/json", **world.sender_auth).status_code == 405
    assert client.delete(url, **world.sender_auth).status_code == 405
    # Any staff of the sender may read it, location-scoped roles at her branch.
    assert client.get(url, **world.provider_auth).status_code == 200


def test_location_scoped_staff_see_only_their_branch_history(world, client, completed, make_staff):
    from django.conf import settings  # noqa: PLC0415

    elsewhere = make_staff(world.sender.org, settings.ROLE_NURSE, "snurse2@sender.test")
    listing = client.get("/api/transferred-patients/", **_auth_for(client, elsewhere.email)).json()
    assert listing["count"] == 0
    assert client.get("/api/transferred-patients/", **world.cm_auth).json()["count"] == 1


def test_the_snapshot_and_history_cannot_be_rewritten(world, completed):
    import pytest  # noqa: PLC0415
    from django.db import connection, transaction  # noqa: PLC0415
    from django.db.utils import InternalError, ProgrammingError  # noqa: PLC0415

    snapshot = TransferredPatientSnapshot.objects.get(transfer_id=completed["id"])
    with pytest.raises(RuntimeError):
        snapshot.save()
    for table in (
        "transfers_transferredpatientsnapshot",
        "transfers_transfersnapshotitem",
        "transfers_patienttransferevent",
    ):
        with pytest.raises((InternalError, ProgrammingError)), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"UPDATE {table} SET id = id")  # noqa: S608 - fixed names
    # 12 since Phase 17 (the tasks_cancelled step).
    assert PatientTransferEvent.objects.filter(transfer_id=completed["id"]).count() == 12


# ── Uniqueness at the receiver ───────────────────────────────────────────────


def test_national_id_clash_is_a_clear_409_and_nothing_moves(world, client, requested):
    from momcare_platform.core.patients.services import onboard_patient  # noqa: PLC0415

    onboard_patient(
        organization=world.receiver.org,
        patient_data={"first_name": "Other", "last_name": "Woman", "national_id": world.patient.national_id},
    )
    url = f"/api/patient-transfers/{requested['id']}/accept/"
    response = post(client, url, world.receiver_auth)
    assert response.status_code == 409
    assert response.json()["code"] == "national_id_conflict"
    assert "national ID is already registered at your hospital" in response.json()["detail"]

    transfer = PatientTransfer.objects.get(pk=requested["id"])
    assert transfer.status == PatientTransfer.STATUS_REQUESTED
    world.patient.refresh_from_db()
    assert world.patient.organization_id == world.sender.org.id
    assert not TransferredPatientSnapshot.objects.filter(transfer=transfer).exists()
    assert world.band.__class__.objects.get(pk=world.band.pk).assigned_pregnancy_id == world.pregnancy.id
    # The refusal is on the record for both sides.
    kinds = [
        e["kind"] for e in client.get(f"/api/patient-transfers/{transfer.id}/", **world.sender_auth).json()["events"]
    ]
    assert kinds == ["requested", "accept_blocked"]


def test_mrn_clash_at_the_receiver_is_a_409(world, client, requested):
    from momcare_platform.core.patients.services import onboard_patient  # noqa: PLC0415

    onboard_patient(organization=world.receiver.org, patient_data={"first_name": "Other", "mrn": "RCV-1"})
    url = f"/api/patient-transfers/{requested['id']}/accept/"
    response = post(client, url, world.receiver_auth, {"mrn": "rcv-1"})
    assert response.status_code == 409 and response.json()["code"] == "mrn_conflict"
    # Without an MRN she arrives without one (the sender's number is not the receiver's).
    response = post(client, url, world.receiver_auth)
    assert response.status_code == 200
    assert Patient.objects.get(pk=world.patient.pk).mrn is None


def test_default_location_and_requested_branch(world, client):
    first = post(
        client, "/api/patient-transfers/", world.sender_auth, request_body(world, to_location=str(world.r_branch.id))
    ).json()
    response = post(client, f"/api/patient-transfers/{first['id']}/accept/", world.r_cm_auth)
    assert response.status_code == 200
    assert response.json()["final_location"]["id"] == str(world.r_branch.id)
    bad = post(
        client,
        "/api/patient-transfers/",
        world.receiver_auth,
        {**request_body(world), "to_organization": str(world.bystander.org.id)},
    )
    assert bad.status_code == 201  # the receiver can refer her on
    wrong = post(
        client,
        f"/api/patient-transfers/{bad.json()['id']}/accept/",
        world.bystander_auth,
        {"location": str(world.r_main.id)},
    )
    assert wrong.status_code == 400 and wrong.json()["code"] == "bad_location"


def test_an_open_emergency_blocks_the_transfer(world, client, requested):
    from momcare_platform.modules.pregnancy.emergencies.models import EmergencyCase  # noqa: PLC0415

    EmergencyCase.objects.create(
        source=EmergencyCase.SOURCE_SOS,
        severity="critical",
        location_consent_basis=EmergencyCase.CONSENT_SOS_PRESS,
        patient=world.patient,
        patient_user=world.patient.user,
        organization=world.sender.org,
    )
    response = post(client, f"/api/patient-transfers/{requested['id']}/accept/", world.receiver_auth)
    assert response.status_code == 409 and response.json()["code"] == "open_emergency"


def test_an_ngo_band_lent_to_her_stays_on_her(world, client, requested):
    from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

    ngo = Ngo.objects.create(
        name="Band NGO",
        email="band@ngo.test",
        phone="0421234567",
        address="1 Road",
        registration_authority="Other",
        registration_type="Other",
        registration_number="BAND-1",
        registration_date=timezone.now().date(),
        rep_name="Rep",
        rep_national_id="35202-1234567-1",
        rep_designation="Director",
        rep_email="rep@ngo.test",
        rep_phone="03001234567",
        status=Ngo.STATUS_VERIFIED,
        band_code="BN1",
    )
    world.band.assigned_pregnancy = None
    world.band.status = Device.STATUS_IN_STOCK
    world.band.save()
    ngo_band = Device.objects.create(
        owner_ngo=ngo,
        ngo_status=Device.NGO_DEPLOYED,
        serial_number="NGO-BAND-1",
        status=Device.STATUS_ASSIGNED,
        assigned_pregnancy=world.pregnancy,
        assigned_at=timezone.now(),
    )
    assert post(client, f"/api/patient-transfers/{requested['id']}/accept/", world.receiver_auth).status_code == 200
    ngo_band.refresh_from_db()
    assert ngo_band.assigned_pregnancy_id == world.pregnancy.id and ngo_band.owner_ngo_id == ngo.id


def test_her_ai_summary_follows_her(world, completed):
    # Reached through patient.organization: no column of its own to move.
    summary = AISummary.objects.filter(patient=world.patient).first()
    if summary is not None:
        assert summary.patient.organization_id == world.receiver.org.id


def test_the_database_keeps_one_open_transfer_per_patient(world, requested):
    """The service checks first; the partial unique index is what holds when
    two requests race past that check."""
    import pytest  # noqa: PLC0415
    from django.db import IntegrityError, transaction  # noqa: PLC0415

    with pytest.raises(IntegrityError), transaction.atomic():
        PatientTransfer.objects.create(
            patient=world.patient,
            from_organization=world.sender.org,
            to_organization=world.bystander.org,
            from_organization_name="Sender Hospital",
            to_organization_name="Bystander Hospital",
            reason="other",
            requested_by=world.sender.admin,
            requested_by_name="Admin",
        )


def test_another_branchs_care_manager_cannot_see_or_cancel_an_outgoing_transfer(
    client, world, requested, make_staff, auth
):
    """A care manager may request a transfer only for her branches' patients;
    she could still read and cancel any branch's outgoing transfer."""
    from django.conf import settings  # noqa: PLC0415

    from momcare_platform.core.locations.models import Location  # noqa: PLC0415

    elsewhere = Location.objects.create(organization=world.sender.org, name="Sender East Wing")
    other_cm = make_staff(world.sender.org, settings.ROLE_CARE_MANAGER, "east-cm@sender.test")
    other_cm.locations.add(elsewhere)
    headers = auth(other_cm.email)
    url = f"/api/patient-transfers/{requested['id']}/"

    assert client.get(url, **headers).status_code == 404
    assert post(client, f"{url}cancel/", headers, {"reason": "x"}).status_code == 404
    assert requested["id"] not in json.dumps(client.get("/api/patient-transfers/", **headers).json())
    assert client.get(url, **world.cm_auth).status_code == 200  # her own branch's care manager


def test_the_senders_copy_never_keeps_a_mental_health_alert(world, client, requested):
    """A High mental-health alert says she answered the self-harm question;
    screenings stay out of the sender's copy (design 4.2) and so does it now
    (12 Dec 2026)."""
    from momcare_platform.modules.pregnancy.alerts.models import Alert  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.alerts.services import raise_source_alert  # noqa: PLC0415

    raise_source_alert(world.pregnancy, source=Alert.SOURCE_MENTAL_HEALTH, level="high", reason="Screening answer.")
    accepted = client.post(
        f"/api/patient-transfers/{requested['id']}/accept/",
        data=json.dumps({"location": str(world.r_branch.id), "mrn": "RCV-0043"}),
        content_type="application/json",
        **world.receiver_auth,
    )
    assert accepted.status_code == 200, accepted.content

    row = client.get("/api/transferred-patients/", **world.sender_auth).json()["results"][0]
    detail = client.get(f"/api/transferred-patients/{row['id']}/", **world.sender_auth).json()
    assert detail["record"]["alerts"], "the vitals alert is still copied"
    assert all(a["source"] != "mental_health" for a in detail["record"]["alerts"])
