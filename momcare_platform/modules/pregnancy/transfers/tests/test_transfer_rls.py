"""Phase 11 "Done when", inside Postgres.

The suite's own database role bypasses RLS, so the API tests prove only the
application layer. These run as a freshly created NOBYPASSRLS role (created
inside the test's transaction, so it rolls back -- the Phase 10A technique):

- counting rows per tenant: the sender sees **nothing** of her live record
  after the transfer -- not even a reading recorded after it -- only its own
  frozen copy; the receiver sees everything; a third hospital sees neither;
- the real endpoints, served while the connection *is* that role: the receiver
  reads her whole record without a server error (no join to a sender row it
  can no longer see), the sender gets 404s and its history copy.
"""

from __future__ import annotations

import uuid

import pytest
from django.db import connection

from momcare_platform.core.monitoring.models import MonitoringNote
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import count_as, probe_role
from momcare_platform.modules.pregnancy.transfers.tests.conftest import post, record_reading, request_body

LIVE_TABLES_BY_PREGNANCY = ("monitoring_vitalreading", "monitoring_riskassessment", "alerts_alert")


def _where(column: str, value) -> str:
    return f"WHERE {column} = '{value}'"


@pytest.fixture
def note(world):
    """Entries written by the sender's staff, whose accounts the receiver's
    RLS cannot see after the transfer -- the case that used to drop rows from
    the receiver's lists (an INNER JOIN to an invisible author) or raise."""
    from datetime import timedelta  # noqa: PLC0415

    from django.utils import timezone  # noqa: PLC0415

    from momcare_platform.core.monitoring.models import MonitoringSession, PatientStatus  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.adherence.models import MedicationSchedule  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.care_plans.models import CarePlan, CarePlanMedication  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.labs.models import LabResult, LabReview  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.vitals.models import DataBoundChange  # noqa: PLC0415

    provider, patient, pregnancy = world.provider, world.patient, world.pregnancy
    session = MonitoringSession.objects.create(
        patient=patient, pregnancy=pregnancy, duration_seconds=300, added_by=provider
    )
    MonitoringNote.objects.create(
        patient=patient, pregnancy=pregnancy, session=session, note="Session note.", added_by=provider
    )
    PatientStatus.objects.create(
        patient=patient,
        pregnancy=pregnancy,
        name="Watch",
        description="Close watch",
        color="#ff0000",
        added_by=provider,
    )
    review = LabReview.objects.create(
        organization=world.sender.org,
        patient=patient,
        pregnancy=pregnancy,
        document=world.document,
        source=LabReview.SOURCE_STAFF,
        uploaded_by=provider,
        status=LabReview.STATUS_VERIFIED,
        reviewed_by=provider,
        reviewed_at=timezone.now(),
    )
    LabResult.objects.create(
        organization=world.sender.org,
        patient=patient,
        pregnancy=pregnancy,
        lab_review=review,
        source_document=world.document,
        analyte="hemoglobin",
        value=10.5,
        unit="g/dL",
        collected_on=timezone.now().date(),
        verified_by=provider,
        verified_at=timezone.now(),
    )
    plan = CarePlan.objects.filter(pregnancy=pregnancy).first() or CarePlan.objects.create(
        pregnancy=pregnancy,
        month_number=5,
        period_start=timezone.now().date(),
        period_end=timezone.now().date() + timedelta(days=28),
    )
    medication = CarePlanMedication.objects.create(care_plan=plan, text="Iron 60 mg daily", added_by=provider)
    MedicationSchedule.objects.create(
        organization=world.sender.org,
        pregnancy=pregnancy,
        medication=medication,
        times=["09:00"],
        start_date=timezone.now().date(),
        created_by=provider,
        updated_by=provider,
    )
    DataBoundChange.objects.create(
        organization=world.sender.org,
        level="patient",
        patient=patient,
        metric="heart_rate",
        new_min=60,
        new_max=95,
        reason="Her usual resting rate.",
        changed_by=provider,
    )
    return MonitoringNote.objects.create(
        patient=patient, pregnancy=pregnancy, note="Called her; BP repeated.", added_by=provider
    )


def test_sender_sees_nothing_new_and_receiver_sees_everything(world, client, note, completed):
    pregnancy, patient = world.pregnancy.pk, world.patient.pk
    sender, receiver, bystander = world.sender.org.pk, world.receiver.org.pk, world.bystander.org.pk
    # A reading recorded after the transfer.
    record_reading(world.pregnancy, minutes_ago=0, systolic_bp=150, diastolic_bp=95, heart_rate=88)

    with connection.cursor() as cursor:
        role = probe_role(cursor)
        by_pregnancy = _where("pregnancy_id", pregnancy)
        for table in LIVE_TABLES_BY_PREGNANCY:
            assert count_as(cursor, role, table, org=sender, where=by_pregnancy) == 0, table
            assert count_as(cursor, role, table, org=bystander, where=by_pregnancy) == 0, table
        assert count_as(cursor, role, "monitoring_vitalreading", org=receiver, where=by_pregnancy) == 2
        assert count_as(cursor, role, "monitoring_riskassessment", org=receiver, where=by_pregnancy) == 2
        assert count_as(cursor, role, "alerts_alert", org=receiver, where=by_pregnancy) >= 1
        by_patient = _where("patient_id", patient)
        for table in (
            "media_mediaasset",
            "symptoms_symptomreport",
            "guidance_patientinstruction",
            "monitoring_databound",
            "patients_patientconsent",
            "patients_emergencycontact",
            "clinical_notes_monitoringnote",
        ):
            assert count_as(cursor, role, table, org=sender, where=by_patient) == 0, table
            assert count_as(cursor, role, table, org=receiver, where=by_patient) >= 1, table
        assert count_as(cursor, role, "patients_patient", org=sender, where=_where("id", patient)) == 0
        assert count_as(cursor, role, "patients_patient", org=receiver, where=_where("id", patient)) == 1
        assert count_as(cursor, role, "patients_pregnancy", org=sender, where=_where("id", pregnancy)) == 0
        assert count_as(cursor, role, "users_user", org=sender, where=_where("id", world.patient.user_id)) == 0
        assert count_as(cursor, role, "users_user", org=receiver, where=_where("id", world.patient.user_id)) == 1

        # The sender's copy: the sender only, and frozen at one reading.
        snapshot = "transfers_transferredpatientsnapshot"
        assert count_as(cursor, role, snapshot, org=sender, where=_where("patient_ref", patient)) == 1
        assert count_as(cursor, role, snapshot, org=receiver) == 0
        assert count_as(cursor, role, snapshot, org=bystander) == 0
        assert count_as(cursor, role, "transfers_transfersnapshotitem", org=sender) == 1
        assert count_as(cursor, role, "transfers_transfersnapshotitem", org=receiver) == 0

        # The transfer and its history: exactly the two hospitals.
        for table, where in (
            ("transfers_patienttransfer", _where("id", completed["id"])),
            ("transfers_patienttransferevent", _where("transfer_id", completed["id"])),
        ):
            assert count_as(cursor, role, table, org=sender, where=where) >= 1, table
            assert count_as(cursor, role, table, org=receiver, where=where) >= 1, table
            assert count_as(cursor, role, table, org=bystander, where=where) == 0, table
            assert count_as(cursor, role, table, where=where) == 0, table  # nothing set: fail closed
            assert count_as(cursor, role, table, ngo=uuid.uuid4(), where=where) == 0, table


def test_the_receiver_sees_only_her_summary_before_acceptance_in_postgres(world, client, requested):
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        receiver = world.receiver.org.pk
        assert count_as(cursor, role, "transfers_patienttransfer", org=receiver) == 1
        assert count_as(cursor, role, "patients_patient", org=receiver, where=_where("id", world.patient.pk)) == 0
        where = _where("pregnancy_id", world.pregnancy.pk)
        for table in LIVE_TABLES_BY_PREGNANCY:
            assert count_as(cursor, role, table, org=receiver, where=where) == 0, table


# ── The endpoints, served as the restricted role ─────────────────────────────


def _become_app_role(cursor) -> None:
    """Switch this connection, for the rest of the test's transaction, to a
    NOBYPASSRLS role holding the grants the production app role has."""
    role = f"xfer_app_{uuid.uuid4().hex[:10]}"
    cursor.execute(f'CREATE ROLE "{role}" NOLOGIN NOBYPASSRLS')
    cursor.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
    cursor.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"')
    cursor.execute(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO "{role}"')
    cursor.execute(f'SET LOCAL ROLE "{role}"')
    cursor.execute("SELECT set_config('app.rls_bypass', '', true)")


def test_endpoints_under_rls_after_the_transfer(world, client, note, completed):
    pid, prid = world.patient.pk, world.pregnancy.pk
    # Her app on a fresh sign-in (the token now carries the receiver). Signed
    # in before the role switch: this harness cannot sign in under the
    # restricted role (see the Phase 11 design doc, "Found on the way").
    from momcare_platform.core.media.tests.fixtures import MOTHER_PASSWORD  # noqa: PLC0415

    login = client.post(
        "/api/auth/login/",
        data={"email": "mother@sender.test", "password": MOTHER_PASSWORD},
        content_type="application/json",
    )
    assert login.status_code == 200, login.content[:300]
    mother = {"HTTP_AUTHORIZATION": f"Bearer {login.json()['access']}"}
    with connection.cursor() as cursor:
        _become_app_role(cursor)

    receiver = world.receiver_auth
    failures: list[tuple] = []
    for url in (
        f"/api/patients/{pid}/",
        f"/api/patients/{pid}/pregnancies/{prid}/",
        f"/api/pregnancies/{prid}/readings/",
        f"/api/pregnancies/{prid}/readings/latest/",
        f"/api/pregnancies/{prid}/risk/",
        f"/api/pregnancies/{prid}/vitals-summary/",
        f"/api/pregnancies/{prid}/instructions/",
        f"/api/patients/{pid}/monitoring/",
        f"/api/patients/{pid}/monitoring/notes/",
        "/api/patients/",
        "/api/alerts/",
        f"/api/documents/?patient={pid}",
        f"/api/symptom-reports/?patient={pid}",
        f"/api/lab-results/?patient={pid}",
        f"/api/data-bounds/?patient={pid}",
        f"/api/patients/{pid}/consents/",
        f"/api/patients/{pid}/emergency-contacts/",
        f"/api/patient-transfers/{completed['id']}/",
        "/api/patient-transfers/incoming/",
        f"/api/patients/{pid}/statuses/",
        f"/api/patients/{pid}/monitoring/sessions/",
        f"/api/lab-reviews/?patient={pid}",
        f"/api/data-bounds/history/?patient={pid}",
        f"/api/care-plans/?pregnancy={prid}",
        f"/api/pregnancies/{prid}/current-care-plan/",
        f"/api/pregnancies/{prid}/current-care-plan/medications/",
        f"/api/pregnancies/{prid}/medication-adherence/",
    ):
        response = client.get(url, **receiver)
        if response.status_code != 200:
            failures.append((url, response.status_code, response.content[:200]))
            continue
        body = response.json()
        # A paginated list whose rows were dropped by a join to an author the
        # receiver cannot see would report more rows than it returns.
        if (
            isinstance(body, dict)
            and "count" in body
            and body["count"] <= 25
            and body["count"] != len(body["results"])
        ):
            failures.append((url, "rows dropped", body["count"], len(body["results"])))
    assert not failures, failures
    plans = client.get(f"/api/care-plans/?pregnancy={prid}", **receiver).json()["results"]
    for plan in plans:
        response = client.get(f"/api/care-plans/{plan['id']}/", **receiver)
        assert response.status_code == 200, response.content[:300]
    assert "Iron 60 mg" in str(
        client.get(f"/api/pregnancies/{prid}/current-care-plan/medications/", **receiver).json()
    )
    assert len(client.get(f"/api/patients/{pid}/monitoring/notes/", **receiver).json()["results"]) == 2
    assert client.get(f"/api/lab-results/?patient={pid}", **receiver).json()["count"] == 1

    alerts = client.get("/api/alerts/", **receiver).json()["results"]
    alert = next(a for a in alerts if a["patient_id"] == str(pid))
    detail = client.get(f"/api/alerts/{alert['id']}/", **receiver)
    assert detail.status_code == 200, detail.content[:300]
    notes = client.get(f"/api/patients/{pid}/monitoring/notes/", **receiver).json()
    assert "BP repeated" in str(notes)
    # The receiver can work on her: assign its own clinician.
    assigned = client.patch(
        f"/api/patients/{pid}/pregnancies/{prid}/",
        data={"provider": str(world.r_provider.staff.id)},
        content_type="application/json",
        **receiver,
    )
    assert assigned.status_code == 200, assigned.content[:300]

    sender = world.sender_auth
    assert client.get(f"/api/patients/{pid}/", **sender).status_code == 404
    assert client.get(f"/api/pregnancies/{prid}/readings/", **sender).status_code == 404
    assert str(pid) not in str(client.get("/api/alerts/", **sender).json())
    history = client.get("/api/transferred-patients/", **sender)
    assert history.status_code == 200 and history.json()["count"] == 1
    snapshot_id = history.json()["results"][0]["id"]
    for url in (
        f"/api/transferred-patients/{snapshot_id}/",
        f"/api/transferred-patients/{snapshot_id}/readings/",
        f"/api/patient-transfers/{completed['id']}/",
        "/api/patient-transfers/outgoing/",
        "/api/appointments/",
    ):
        response = client.get(url, **sender)
        assert response.status_code == 200, (url, response.status_code, response.content[:300])

    for url in ("/api/my-hospital/", f"/api/pregnancies/{prid}/my-readings/", "/api/my-notifications/"):
        response = client.get(url, **mother)
        assert response.status_code == 200, (url, response.status_code, response.content[:300])
    assert client.get("/api/my-hospital/", **mother).json()["hospital"]["name"] == "Receiver Hospital"


def test_accept_and_request_work_under_rls(world, client):
    """The request (sender's session), the decline and the acceptance run as
    the restricted role: the acceptance is the sanctioned bypass, the rest
    stays inside each hospital's own policy."""
    with connection.cursor() as cursor:
        _become_app_role(cursor)
    first = post(client, "/api/patient-transfers/", world.sender_auth, request_body(world))
    assert first.status_code == 201, first.content[:300]
    declined = post(
        client, f"/api/patient-transfers/{first.json()['id']}/decline/", world.receiver_auth, {"reason": "Full."}
    )
    assert declined.status_code == 200, declined.content[:300]
    second = post(client, "/api/patient-transfers/", world.sender_auth, request_body(world))
    assert second.status_code == 201, second.content[:300]
    accepted = post(client, f"/api/patient-transfers/{second.json()['id']}/accept/", world.receiver_auth)
    assert accepted.status_code == 200, accepted.content[:300]
    assert accepted.json()["status"] == "completed"
