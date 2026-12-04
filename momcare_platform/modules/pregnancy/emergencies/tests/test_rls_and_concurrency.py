"""The two "Done when" proofs that need the database itself (Phase 10B):

- **First accept wins under concurrency**: two NGOs accept the same request at
  the same instant, on two real connections, five times over; exactly one wins
  each time.
- **Access ends at close, in Postgres**: queries run as a freshly created
  NOBYPASSRLS role (created inside the test's transaction, so it rolls back)
  see her location only through an active grant, and nothing once the case is
  closed -- plus every other policy of the phase.
"""

from __future__ import annotations

import threading
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.db.utils import InternalError, ProgrammingError

from momcare_platform.core.ngo.tests.fixtures import punjab
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.emergencies import notes as coordination
from momcare_platform.modules.pregnancy.emergencies import services
from momcare_platform.modules.pregnancy.emergencies.models import (
    EmergencyAccessGrant,
    EmergencyCase,
    EmergencyEvent,
)
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import count_as, probe_role
from momcare_platform.modules.pregnancy.outreach.models import HealthCamp, Programme

# ── First accept wins ───────────────────────────────────────────────────────
#
# The race needs rows two other connections can see, so they must be committed.
# A ``transaction=True`` test would flush the shared, reused test database
# afterwards and take the migration-seeded rows (roles, geo areas) with it (the
# incident ``scripts/verify_rls.py`` and ``core/ai/tests/test_lock_scope_locking.py``
# document). Instead this test commits a minimal set of its own rows outside
# the usual test transaction and deletes exactly those rows afterwards.


def _commit_race_rows(round_: int):
    from django.utils import timezone  # noqa: PLC0415

    from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.emergencies.models import EmergencyOffer  # noqa: PLC0415

    ngos = [
        Ngo.objects.create(
            name=f"Race NGO {round_}{tag}",
            email=f"race{round_}{tag}@ngo.test",
            phone="0421234567",
            address="1 Race Road",
            registration_authority="Other",
            registration_type="Other",
            registration_number=f"RACE-{round_}{tag}",
            registration_date=timezone.now().date(),
            rep_name="Race Rep",
            rep_national_id="35202-1234567-1",
            rep_designation="Director",
            rep_email=f"rep{round_}{tag}@ngo.test",
            rep_phone="03001234567",
            status=Ngo.STATUS_VERIFIED,
            band_code=f"RC{round_}{tag}",
        )
        for tag in ("A", "B")
    ]
    case = EmergencyCase.objects.create(
        source=EmergencyCase.SOURCE_SOS,
        severity="critical",
        location_consent_basis=EmergencyCase.CONSENT_SOS_PRESS,
    )
    for ngo in ngos:
        EmergencyOffer.objects.create(case=case, ngo=ngo)
    return case, ngos


def _delete_race_rows(case_ids, ngo_ids) -> None:
    with connection.cursor() as cursor:
        cursor.execute("BEGIN")
        cursor.execute("ALTER TABLE emergencies_emergencyevent DISABLE TRIGGER append_only")
        cursor.execute("DELETE FROM emergencies_emergencyevent WHERE case_id = ANY(%s)", [case_ids])
        cursor.execute("ALTER TABLE emergencies_emergencyevent ENABLE TRIGGER append_only")
        for table in ("emergencies_emergencyaccessgrant", "emergencies_emergencyoffer"):
            cursor.execute(f"DELETE FROM {table} WHERE case_id = ANY(%s)", [case_ids])  # noqa: S608 - fixed names
        cursor.execute("DELETE FROM emergencies_emergencycase WHERE id = ANY(%s)", [case_ids])
        cursor.execute("DELETE FROM ngo_ngo WHERE id = ANY(%s)", [ngo_ids])
        cursor.execute("COMMIT")


def test_first_accept_wins_under_concurrency(django_db_setup, django_db_blocker):
    case_ids: list = []
    ngo_ids: list = []
    with django_db_blocker.unblock():
        try:
            for round_ in range(5):
                case, ngos = _commit_race_rows(round_)
                case_ids.append(case.pk)
                ngo_ids.extend(n.pk for n in ngos)
                barrier = threading.Barrier(len(ngos))
                results: dict = {}

                def attempt(ngo, case_id=case.pk, barrier=barrier, results=results):
                    try:
                        fresh = EmergencyCase.objects.get(pk=case_id)
                        barrier.wait(timeout=10)
                        services.accept(fresh, ngo_id=ngo.pk, by=None)
                        results[ngo.pk] = "won"
                    except services.EmergencyError as exc:
                        results[ngo.pk] = exc.code
                    finally:
                        connection.close()

                threads = [threading.Thread(target=attempt, args=(ngo,)) for ngo in ngos]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=30)
                assert sorted(results.values()) == ["already_accepted", "won"], (round_, results)
                winner = next(ngo for ngo, outcome in results.items() if outcome == "won")
                case.refresh_from_db()
                assert case.status == "accepted" and case.owner_ngo_id == winner
                assert EmergencyAccessGrant.objects.filter(case=case).count() == 1
                assert EmergencyEvent.objects.filter(case=case, event_type="accepted").count() == 1
        finally:
            _delete_race_rows(case_ids, ngo_ids)
            connection.close()


# ── RLS ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def accepted(world):
    """An SOS from her (enrolled at the hospital), accepted by NGO one, with a
    coordination note, a camp and a programme for NGO one, and a notification
    for NGO one's admin."""
    case, _ = services.send_sos(
        world.enrolled_user, acknowledged=True, latitude=Decimal("31.5"), longitude=Decimal("74.3")
    )
    pending, _ = services.send_sos(world.unenrolled, acknowledged=True)
    services.accept(case, ngo_id=world.one.ngo.pk, by=world.one.admin)
    subject = coordination.ngo_subject(world.one.ngo.pk, case_id=case.pk)
    coordination.add_note(subject, author=world.one.admin, side="ngo", body="Crew is 10 minutes out.")
    from django.utils import timezone  # noqa: PLC0415

    HealthCamp.objects.create(
        ngo=world.one.ngo,
        title="Antenatal camp",
        starts_at=timezone.now(),
        ends_at=timezone.now() + timedelta(hours=4),
        admin1=punjab(),
        address="Community hall",
    )
    Programme.objects.create(ngo=world.one.ngo, name="Safe Motherhood", starts_on=timezone.now().date())
    return type("A", (), {"case": case, "pending": pending})


def _where_case(case):
    return f"WHERE case_id = '{case.pk}'"


def test_her_location_is_visible_only_through_an_active_grant(world, accepted):
    case = accepted.case
    one, two, org = world.one.ngo.pk, world.two.ngo.pk, world.hospital.org.pk
    contact = "emergencies_emergencycontact"
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        assert count_as(cursor, role, contact, ngo=one, where=_where_case(case)) == 1
        assert count_as(cursor, role, contact, ngo=two, where=_where_case(case)) == 0
        assert count_as(cursor, role, contact, org=org, where=_where_case(case)) == 1
        assert count_as(cursor, role, contact, org=world.other_hospital.org.pk) == 0
        assert count_as(cursor, role, contact) == 0
        # The pending case (no grant yet) shows its location to no NGO.
        assert count_as(cursor, role, contact, ngo=one, where=_where_case(accepted.pending)) == 0
    # Close it: the grant is revoked and Postgres stops showing the row.
    for action in ("dispatch", "en_route", "arrive", "hand_over"):
        services.advance(case, action=action, ngo_id=one, by=world.one.admin, ambulance_id=world.ambulance.pk)
    services.close(case, side="ngo", by=world.one.admin, ngo_id=one)
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        assert count_as(cursor, role, contact, ngo=one, where=_where_case(case)) == 0
        # The case itself stays in the NGO's history (area, timings), and the hospital keeps all.
        assert count_as(cursor, role, "emergencies_emergencycase", ngo=one, where=f"WHERE id = '{case.pk}'") == 1
        assert count_as(cursor, role, contact, org=org, where=_where_case(case)) == 1


def test_an_expired_grant_closes_the_location_in_postgres(world, accepted):
    from django.utils import timezone  # noqa: PLC0415

    EmergencyAccessGrant.objects.filter(case=accepted.case).update(expires_at=timezone.now() - timedelta(seconds=1))
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        assert count_as(cursor, role, "emergencies_emergencycontact", ngo=world.one.ngo.pk) == 0


def test_case_visibility_follows_routing(world, accepted):
    one, two, far = world.one.ngo.pk, world.two.ngo.pk, world.far.ngo.pk
    table = "emergencies_emergencycase"
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        # NGO one owns the first and is offered the second; NGO two only the
        # still-requested one (its view of the accepted case closed); Sindh none.
        assert count_as(cursor, role, table, ngo=one) == 2
        assert count_as(cursor, role, table, ngo=two) == 1
        assert count_as(cursor, role, table, ngo=two, where=f"WHERE id = '{accepted.case.pk}'") == 0
        assert count_as(cursor, role, table, ngo=far) == 0
        # The hospital sees its patient's case only (the other is pre-enrolment, no hospital).
        assert count_as(cursor, role, table, org=world.hospital.org.pk) == 1
        assert count_as(cursor, role, table, org=world.other_hospital.org.pk) == 0
        assert count_as(cursor, role, table) == 0
        # Events follow the case; offers and grants are per NGO.
        assert count_as(cursor, role, "emergencies_emergencyevent", ngo=two, where=_where_case(accepted.case)) == 0
        assert count_as(cursor, role, "emergencies_emergencyevent", ngo=one, where=_where_case(accepted.case)) >= 3
        assert count_as(cursor, role, "emergencies_emergencyoffer", ngo=two) == 2
        assert count_as(cursor, role, "emergencies_emergencyoffer", org=world.hospital.org.pk) == 0
        assert count_as(cursor, role, "emergencies_emergencyaccessgrant", ngo=one) == 1
        assert count_as(cursor, role, "emergencies_emergencyaccessgrant", ngo=two) == 0
        assert count_as(cursor, role, "emergencies_emergencyaccessgrant", org=world.hospital.org.pk) == 1


def test_fleet_outreach_and_notes_are_scoped_to_their_tenants(world, accepted):
    one, two, org = world.one.ngo.pk, world.two.ngo.pk, world.hospital.org.pk
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        for table in (
            "emergencies_ambulance",
            "outreach_healthcamp",
            "outreach_programme",
        ):
            assert count_as(cursor, role, table, ngo=one) == 1, table
            assert count_as(cursor, role, table, org=org) == 0, table
            assert count_as(cursor, role, table) == 0, table
        assert count_as(cursor, role, "emergencies_ambulance", ngo=two) == 1  # its own
        assert count_as(cursor, role, "outreach_healthcamp", ngo=two) == 0
        # Coordination notes: exactly the two tenants.
        note = "emergencies_coordinationnote"
        assert count_as(cursor, role, note, ngo=one) == 1
        assert count_as(cursor, role, note, org=org) == 1
        assert count_as(cursor, role, note, ngo=two) == 0
        assert count_as(cursor, role, note, org=world.other_hospital.org.pk) == 0
        assert count_as(cursor, role, note) == 0


def test_ngo_notifications_are_visible_only_to_their_ngo(world, accepted):
    table = "organization_notification"
    assert Notification.objects.filter(ngo=world.one.ngo).exists()
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        ours = count_as(cursor, role, table, ngo=world.one.ngo.pk)
        assert ours == Notification.objects.filter(ngo=world.one.ngo).count() > 0
        assert count_as(cursor, role, table, ngo=world.far.ngo.pk) == 0
        # A hospital session sees its own rows only, never an NGO member's.
        assert count_as(cursor, role, table, org=world.hospital.org.pk, where="WHERE ngo_id IS NOT NULL") == 0


def test_events_and_notes_are_append_only_in_the_database(world, accepted):
    for table in ("emergencies_emergencyevent", "emergencies_coordinationnote"):
        with pytest.raises((InternalError, ProgrammingError)), connection.cursor() as cursor:
            cursor.execute("SAVEPOINT append_only")
            try:
                cursor.execute(f"UPDATE {table} SET created_at = now()")  # noqa: S608 - fixed names
            finally:
                cursor.execute("ROLLBACK TO SAVEPOINT append_only")


@pytest.mark.django_db
def test_policies_are_fail_closed_on_the_tenant_variables():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename, qual FROM pg_policies WHERE schemaname = 'public' AND "
            "(tablename LIKE 'emergencies_%%' OR tablename LIKE 'outreach_%%')"
        )
        rows = dict(cursor.fetchall())
    assert set(rows) == {
        "emergencies_ambulance",
        "emergencies_crewmember",
        "emergencies_emergencycase",
        "emergencies_emergencycontact",
        "emergencies_emergencyoffer",
        "emergencies_emergencyaccessgrant",
        "emergencies_emergencyevent",
        "emergencies_coordinationnote",
        "outreach_healthcamp",
        "outreach_healthcampcoordinator",
        "outreach_programme",
        "outreach_beneficiary",
        # Phase 21: feedback surveys.
        "outreach_survey",
        "outreach_surveyresponse",
        # Phase 22: live ambulance positions, the crew rota, training records.
        "emergencies_ambulanceposition",
        "emergencies_crewshift",
        "emergencies_trainingrecord",
    }
    for table, qual in rows.items():
        if table == "emergencies_emergencyevent":
            # Through its case, whose own policy is fail-closed.
            assert "emergencies_emergencycase" in qual
        else:
            assert "NULLIF(current_setting('app.current_ngo_id'" in qual, table


# ── The whole flow with RLS enforced ────────────────────────────────────────


def test_the_emergency_flow_works_with_rls_enforced(client, world):
    """Every request below runs as a NOBYPASSRLS role (``SET LOCAL ROLE`` for
    the rest of the test transaction), the way the restricted production role
    meets the policies: her SOS, routing, the accept, the steps, the notes, the
    close -- and her location really disappears for the NGO at close."""
    from momcare_platform.modules.pregnancy.emergencies.tests.conftest import post, sos  # noqa: PLC0415

    headers = {
        "mother": world.enrolled_auth(),
        "one": world.ngo_one(),
        "two": world.ngo_two(),
        "hospital": world.hospital_admin(),
    }
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        cursor.execute(f'GRANT ALL ON ALL TABLES IN SCHEMA public TO "{role}"')
        cursor.execute(f'GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO "{role}"')
        cursor.execute(f'SET LOCAL ROLE "{role}"')
    made = sos(client, headers["mother"])
    assert made.status_code == 201, made.content
    case_id = made.json()["case"]["id"]
    assert client.get("/api/ngo/emergencies/?view=incoming", **headers["two"]).json()["count"] == 1
    accepted = post(client, f"/api/ngo/emergencies/{case_id}/accept/", headers["one"])
    assert accepted.status_code == 200, accepted.content
    assert accepted.json()["location"]["latitude"] is not None
    assert client.get(f"/api/ngo/emergencies/{case_id}/", **headers["two"]).status_code == 404
    dispatched = post(
        client, f"/api/ngo/emergencies/{case_id}/dispatch/", headers["one"], {"ambulance": str(world.ambulance.pk)}
    )
    assert dispatched.status_code == 200, dispatched.content
    for action in ("en-route", "arrive", "hand-over"):
        assert post(client, f"/api/ngo/emergencies/{case_id}/{action}/", headers["one"]).status_code == 200, action
    note = post(client, "/api/ngo/coordination-notes/", headers["one"], {"case": case_id, "body": "Arriving now."})
    assert note.status_code == 201, note.content
    reply = post(client, "/api/coordination-notes/", headers["hospital"], {"case": case_id, "body": "Ready."})
    assert reply.status_code == 201, reply.content
    hospital_view = client.get(f"/api/emergencies/{case_id}/", **headers["hospital"])
    assert hospital_view.status_code == 200 and hospital_view.json()["patient"] is not None
    closed = post(client, f"/api/ngo/emergencies/{case_id}/close/", headers["one"])
    assert closed.status_code == 200, closed.content
    assert closed.json()["location"] is None and closed.json()["callback_phone"] is None
    for url in ("/api/ngo/dashboard/", "/api/ngo/reports/", "/api/ngo/notifications/", "/api/ngo/settings/"):
        assert client.get(url, **headers["one"]).status_code == 200, url
    assert client.get("/api/my-emergency/", **headers["mother"]).json()["case"]["status"] == "closed"
    # Outreach under the same role: a camp she can find, a programme, a beneficiary.
    from django.utils import timezone  # noqa: PLC0415

    start = timezone.now() + timedelta(days=2)
    camp = client.post(
        "/api/ngo/camps/",
        data={
            "title": "Antenatal camp",
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(hours=4)).isoformat(),
            "admin1": punjab().pk,
            "admin2": world.lahore.pk,
            "address": "Community hall, Lahore",
            "latitude": "31.52",
            "longitude": "74.35",
            "coordinators": [str(world.coordinator.pk)],
        },
        content_type="application/json",
        **headers["one"],
    )
    assert camp.status_code == 201, camp.content
    nearby = client.get("/api/health-camps/?latitude=31.52&longitude=74.35", **headers["mother"])
    assert [c["id"] for c in nearby.json()["results"]] == [camp.json()["id"]]
    programme = post(
        client, "/api/ngo/programmes/", headers["one"], {"name": "Safe Motherhood", "starts_on": "2027-01-01"}
    )
    assert programme.status_code == 201, programme.content
