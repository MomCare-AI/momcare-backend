"""Two decisions on one transfer at the same instant: exactly one wins.

On two real connections (threads), so the row lock in ``_locked`` is what is
tested, not Python ordering. The rows must be committed for the second
connection to see them; a ``transaction=True`` test would flush the shared
test database (and the migration-seeded roles with it -- the incident
``scripts/verify_rls.py`` documents), so like Phase 10B's race test this
commits a minimal set of its own rows and deletes exactly those afterwards.
"""

from __future__ import annotations

import datetime
import threading
import uuid
from unittest import mock

from django.conf import settings
from django.db import connection

from momcare_platform.core.locations.models import Location
from momcare_platform.core.organization.models import Organization
from momcare_platform.core.patients.models import Patient, Pregnancy
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.transfers import services
from momcare_platform.modules.pregnancy.transfers.models import PatientTransfer


def _commit_rows(tag: str) -> dict:
    admin_role = Role.objects.get(code=settings.ROLE_HOSPITAL_ADMIN)
    orgs = [
        Organization.objects.create(
            name=f"Race {side} {tag}",
            status=Organization.STATUS_APPROVED,
            email=f"{side}{tag}@race.test",
            phone="0510000000",
            city="Lahore",
            country="Pakistan",
        )
        for side in ("sender", "receiver")
    ]
    sender, receiver = orgs
    users = [
        User.objects.create_user(
            email=f"{name}{tag}@race.test", password="RacePass!2026", role=admin_role, organization=org
        )
        for name, org in (("requester", sender), ("one", receiver), ("two", receiver))
    ]
    locations = [
        Location.objects.create(organization=sender, name="Sender Main"),
        Location.objects.create(organization=receiver, name="Receiver Main"),
    ]
    patient = Patient.objects.create(
        location=locations[0],
        organization=sender,
        first_name="Race",
        last_name=tag,
        date_of_birth=datetime.date(1995, 1, 1),
    )
    Pregnancy.objects.create(patient=patient)
    transfer = services.request_transfer(
        patient=patient,
        to_organization_id=receiver.pk,
        reason="higher_level_care",
        note="",
        by=users[0],
    )
    return {"orgs": orgs, "users": users, "locations": locations, "patient": patient, "transfer": transfer}


def _delete_rows(rows: list[dict]) -> None:
    transfer_ids = [str(r["transfer"].pk) for r in rows]
    patient_ids = [str(r["patient"].pk) for r in rows]
    user_ids = [str(u.pk) for r in rows for u in r["users"]]
    location_ids = [str(loc.pk) for r in rows for loc in r["locations"]]
    org_ids = [str(o.pk) for r in rows for o in r["orgs"]]
    with connection.cursor() as cursor:
        cursor.execute("BEGIN")
        # Deferred foreign-key checks would otherwise still be pending when the
        # triggers are re-enabled below, which Postgres refuses.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        append_only = (
            "transfers_patienttransferevent",
            "transfers_transfersnapshotitem",
            "transfers_transferredpatientsnapshot",
        )
        for table in append_only:
            cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER append_only")  # noqa: S608 - fixed names
        cursor.execute("DELETE FROM transfers_patienttransferevent WHERE transfer_id::text = ANY(%s)", [transfer_ids])
        cursor.execute(
            "DELETE FROM transfers_transfersnapshotitem WHERE snapshot_id IN "
            "(SELECT id FROM transfers_transferredpatientsnapshot WHERE transfer_id::text = ANY(%s))",
            [transfer_ids],
        )
        cursor.execute(
            "DELETE FROM transfers_transferredpatientsnapshot WHERE transfer_id::text = ANY(%s)", [transfer_ids]
        )
        for table in append_only:
            cursor.execute(f"ALTER TABLE {table} ENABLE TRIGGER append_only")  # noqa: S608 - fixed names
        cursor.execute("DELETE FROM transfers_patienttransfer WHERE id::text = ANY(%s)", [transfer_ids])
        cursor.execute("DELETE FROM organization_notification WHERE recipient_id::text = ANY(%s)", [user_ids])
        cursor.execute("DELETE FROM ai_aisummary WHERE patient_id::text = ANY(%s)", [patient_ids])
        cursor.execute("DELETE FROM patients_pregnancy WHERE patient_id::text = ANY(%s)", [patient_ids])
        cursor.execute("DELETE FROM patients_patient WHERE id::text = ANY(%s)", [patient_ids])
        cursor.execute("DELETE FROM locations_location WHERE id::text = ANY(%s)", [location_ids])
        cursor.execute("DELETE FROM users_user WHERE id::text = ANY(%s)", [user_ids])
        cursor.execute("DELETE FROM organization_organization WHERE id::text = ANY(%s)", [org_ids])
        cursor.execute("COMMIT")


def _race(attempts) -> dict:
    barrier = threading.Barrier(len(attempts))
    results: dict = {}

    def run(name, call):
        try:
            barrier.wait(timeout=10)
            call()
            results[name] = "won"
        except services.TransferError as exc:
            results[name] = exc.code
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(name, call)) for name, call in attempts]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results


def test_two_accepts_and_accept_against_cancel(django_db_setup, django_db_blocker):
    rows: list[dict] = []
    # The acceptance refreshes her AI summary after commit; here that would
    # commit an AI provider-config row outside any test transaction (the
    # singleton other tests create), so the refresh is switched off.
    with (
        mock.patch("momcare_platform.core.ai.services.schedule_patient_summary"),
        django_db_blocker.unblock(),
    ):
        try:
            for round_ in range(3):
                world = _commit_rows(f"a{round_}{uuid.uuid4().hex[:4]}")
                rows.append(world)
                transfer, (_, one, two) = world["transfer"], world["users"]
                results = _race(
                    [
                        ("one", lambda t=transfer, u=one: services.accept_transfer(t.pk, by=u)),
                        ("two", lambda t=transfer, u=two: services.accept_transfer(t.pk, by=u)),
                    ]
                )
                assert sorted(results.values()) == ["already_decided", "won"], (round_, results)
                transfer.refresh_from_db()
                assert transfer.status == PatientTransfer.STATUS_COMPLETED
                assert transfer.events.filter(kind="completed").count() == 1
                assert PatientTransfer.objects.filter(pk=transfer.pk, snapshot__isnull=False).count() == 1

            for round_ in range(3):
                world = _commit_rows(f"c{round_}{uuid.uuid4().hex[:4]}")
                rows.append(world)
                transfer, (requester, one, _) = world["transfer"], world["users"]
                results = _race(
                    [
                        ("accept", lambda t=transfer, u=one: services.accept_transfer(t.pk, by=u)),
                        ("cancel", lambda t=transfer, u=requester: services.cancel_transfer(t.pk, by=u)),
                    ]
                )
                assert sorted(results.values()) == ["already_decided", "won"], (round_, results)
                transfer.refresh_from_db()
                patient = Patient.objects.get(pk=world["patient"].pk)
                if results["accept"] == "won":
                    assert transfer.status == PatientTransfer.STATUS_COMPLETED
                    assert patient.organization_id == world["orgs"][1].pk
                else:
                    assert transfer.status == PatientTransfer.STATUS_CANCELLED
                    assert patient.organization_id == world["orgs"][0].pk
                    assert not transfer.events.filter(kind="accepted").exists()
        finally:
            _delete_rows(rows)
            connection.close()
