"""Phase 13: the database-derived ``organization_id`` on the four hot tables.

What has to hold for the direct-column RLS policy to be exactly as strict as
the join it replaced:

- every write derives the column from the row's own chain, whatever the
  application sent (the trigger), and Django reads it back (``db_returning``);
- moving a patient to another hospital moves every copy (the cascade), and a
  move between branches of one hospital leaves them alone;
- inside Postgres, as a NOBYPASSRLS role: no tenant variable -> no rows, another
  hospital -> no rows, her hospital -> her rows;
- the transfer refuses to finish if a copy did not move (transfers/tests).
"""

from __future__ import annotations

import pytest
from django.db import connection

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.locations.models import Location
from momcare_platform.core.media.tests.fixtures import enrolled_mother
from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import count_as, probe_role
from momcare_platform.modules.pregnancy.transfers.tests.conftest import record_reading
from momcare_platform.modules.pregnancy.vitals.models import RiskAssessment, VitalReading

HOT_TABLES = ("monitoring_vitalreading", "monitoring_riskassessment", "alerts_alert", "alerts_alertevent")


@pytest.fixture
def two(make_hospital):
    a = make_hospital("Column Hospital")
    b = make_hospital("Other Column Hospital")
    mother = enrolled_mother(a.org, "mother@column.test")
    other = enrolled_mother(b.org, "mother@othercolumn.test", first_name="Sana")
    mother.refresh_from_db()
    other.refresh_from_db()
    reading = record_reading(mother.current_pregnancy)  # High: assessment + alert + events
    record_reading(other.current_pregnancy)
    return a, b, mother, other, reading


def _rows(pregnancy):
    return [
        VitalReading.objects.filter(pregnancy=pregnancy),
        RiskAssessment.objects.filter(pregnancy=pregnancy),
        Alert.objects.filter(pregnancy=pregnancy),
        AlertEvent.objects.filter(alert__pregnancy=pregnancy),
    ]


@pytest.mark.django_db
def test_every_hot_row_carries_its_hospital_and_django_reads_it_back(two):
    a, _b, mother, _other, reading = two
    # db_returning: the instance already holds the trigger's value.
    assert reading.organization_id == a.org.id
    fresh = VitalReading(
        pregnancy=mother.current_pregnancy, source=VitalReading.SOURCE_MANUAL, recorded_at=reading.recorded_at
    )
    fresh.save()
    assert fresh.organization_id == a.org.id
    for rows in _rows(mother.current_pregnancy):
        assert rows.exists()
        assert set(rows.values_list("organization_id", flat=True)) == {a.org.id}


@pytest.mark.django_db
def test_the_application_cannot_write_another_hospital_into_the_column(two):
    a, b, mother, _other, reading = two
    alert = Alert.objects.get(pregnancy=mother.current_pregnancy)
    with bypass_rls():
        VitalReading.objects.filter(pk=reading.pk).update(organization_id=b.org.id)
        Alert.objects.filter(pk=alert.pk).update(organization_id=b.org.id)
        AlertEvent.objects.filter(alert=alert).update(organization_id=b.org.id)
        # A stale instance saved with a wrong value is corrected too.
        alert.organization_id = b.org.id
        alert.save()
    alert.refresh_from_db()
    assert alert.organization_id == a.org.id
    for rows in _rows(mother.current_pregnancy):
        assert set(rows.values_list("organization_id", flat=True)) == {a.org.id}


@pytest.mark.django_db
def test_moving_her_to_another_hospital_moves_every_copy(two):
    a, b, mother, _other, _reading = two
    with bypass_rls():
        mother.location = Location.objects.filter(organization=b.org).first()
        mother.organization = b.org
        mother.save(update_fields=["location", "organization", "updated_at"])
    for rows in _rows(mother.current_pregnancy):
        assert set(rows.values_list("organization_id", flat=True)) == {b.org.id}


@pytest.mark.django_db
def test_a_move_between_branches_of_one_hospital_changes_nothing(two):
    a, _b, mother, _other, _reading = two
    wing = Location.objects.create(organization=a.org, name="Maternity Wing")
    mother.location = wing
    mother.save(update_fields=["location", "updated_at"])
    for rows in _rows(mother.current_pregnancy):
        assert set(rows.values_list("organization_id", flat=True)) == {a.org.id}


@pytest.mark.django_db
def test_a_pregnancy_moved_to_another_patient_takes_its_rows_along(two):
    _a, b, mother, other, _reading = two
    pregnancy = mother.current_pregnancy
    with bypass_rls():
        other.pregnancies.update(status="delivered")
        pregnancy.patient = other
        pregnancy.save(update_fields=["patient", "updated_at"])
    for rows in _rows(pregnancy):
        assert set(rows.values_list("organization_id", flat=True)) == {b.org.id}


@pytest.mark.django_db
def test_policies_are_the_direct_column_and_fail_closed(two):
    a, b, mother, other, _reading = two
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename, qual FROM pg_policies WHERE policyname = 'tenant_isolation' AND tablename = ANY(%s)",
            [list(HOT_TABLES)],
        )
        policies = dict(cursor.fetchall())
        assert set(policies) == set(HOT_TABLES)
        for qual in policies.values():
            assert qual.startswith("((organization_id = ")
            assert "JOIN" not in qual.upper()
        role = probe_role(cursor)
        for table in HOT_TABLES:
            total_a = count_as(cursor, role, table, org=a.org.id)
            total_b = count_as(cursor, role, table, org=b.org.id)
            assert total_a > 0
            assert total_b > 0
            # No tenant variable at all: nothing, not everything.
            assert count_as(cursor, role, table) == 0
            # Hospital B's session never sees A's rows.
            assert count_as(cursor, role, table, org=b.org.id, where=f"WHERE organization_id = '{a.org.id}'") == 0
            # An NGO session (its own variable only) sees no hospital row.
            assert count_as(cursor, role, table, ngo=a.org.id) == 0


@pytest.mark.django_db
def test_a_write_for_another_hospitals_pregnancy_is_refused_inside_postgres(two):
    """The trigger derives under the caller's RLS: hospital B's session cannot
    see A's pregnancy, so it derives NULL and the insert is refused."""
    _a, b, mother, _other, _reading = two
    from django.db import DatabaseError, transaction  # noqa: PLC0415

    pregnancy_id = str(mother.current_pregnancy.id)
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        cursor.execute(f'GRANT INSERT ON monitoring_vitalreading TO "{role}"')
        cursor.execute("SAVEPOINT write_probe")
        cursor.execute(f'SET LOCAL ROLE "{role}"')
        cursor.execute("SELECT set_config('app.rls_bypass', '', true)")
        cursor.execute("SELECT set_config('app.current_org_id', %s, true)", [str(b.org.id)])
        # Refused by the policy check (NULL is no tenant) before NOT NULL.
        with pytest.raises(DatabaseError, match="row-level security"), transaction.atomic():
            cursor.execute(
                "INSERT INTO monitoring_vitalreading (id, pregnancy_id, source, recorded_at, created_at, "
                "sample_counts, window_quality, unverified_device, glucose_context, organization_id) "
                "VALUES (gen_random_uuid(), %s, 'manual', now(), now(), '{}', '', false, '', %s)",
                [pregnancy_id, str(b.org.id)],
            )
        cursor.execute("ROLLBACK TO SAVEPOINT write_probe")
