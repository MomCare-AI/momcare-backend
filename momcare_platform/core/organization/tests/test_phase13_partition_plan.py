"""Phase 13: the partitioning plan is generated from the catalogue and the
generated cut-over really works -- run here on the test database inside the
test's transaction (rolled back afterwards), never on a real one."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

from momcare_platform.core.common import partitioning
from momcare_platform.core.organization.models import AuditLog


def probe_role(cursor) -> str:
    """A NOBYPASSRLS role created inside the test's own transaction (rolled back with it)."""
    role = f"partition_probe_{uuid.uuid4().hex[:10]}"
    cursor.execute(f'CREATE ROLE "{role}" NOLOGIN NOBYPASSRLS')
    cursor.execute(f'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{role}"')
    cursor.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
    return role


def count_as(cursor, role, table, *, org=None) -> int:
    cursor.execute("SAVEPOINT probe")
    try:
        cursor.execute(f'SET LOCAL ROLE "{role}"')
        cursor.execute("SELECT set_config('app.rls_bypass', '', true)")
        cursor.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org) if org else ""])
        cursor.execute(f"SELECT count(*) FROM {table}")  # noqa: S608 - test tables
        return cursor.fetchone()[0]
    finally:
        cursor.execute("ROLLBACK TO SAVEPOINT probe")


@pytest.mark.django_db
def test_readings_and_assessments_are_reported_as_blocked_by_their_inbound_keys():
    readings = partitioning.inspect_table("monitoring_vitalreading", "recorded_at")
    assert readings.blocked and any("monitoring_riskassessment" in fk for fk in readings.inbound_fks)
    assessments = partitioning.inspect_table("monitoring_riskassessment", "assessed_at")
    assert assessments.blocked and any("alerts_alert" in fk for fk in assessments.inbound_fks)
    with pytest.raises(ValueError, match="blocked"):
        partitioning.generate_ddl(
            "monitoring_vitalreading", "recorded_at", first_month=date(2026, 12, 1), last_month=date(2027, 1, 1)
        )
    audit = partitioning.inspect_table("organization_auditlog", "timestamp")
    assert not audit.blocked and audit.has_policy


@pytest.mark.django_db
def test_the_generated_cut_over_partitions_the_audit_log_and_keeps_rls(make_hospital):
    a = make_hospital("Partition Hospital")
    b = make_hospital("Other Partition Hospital")
    AuditLog.objects.create(user=a.admin, action="READ", resource="patients", resource_id="", endpoint="/api/x/")
    AuditLog.objects.create(user=b.admin, action="READ", resource="patients", resource_id="", endpoint="/api/x/")
    old = AuditLog.objects.create(user=a.admin, action="READ", resource="alerts", resource_id="", endpoint="/api/y/")
    AuditLog.objects.filter(pk=old.pk).update(timestamp=timezone.now() - timedelta(days=400))
    before = AuditLog.objects.count()
    today = timezone.localdate()
    statements = partitioning.generate_ddl(
        "organization_auditlog", "timestamp", first_month=today.replace(day=1), last_month=today.replace(day=1)
    )
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")  # no pending trigger events before ALTER TABLE
        for statement in statements:
            cursor.execute(statement)
        cursor.execute("SELECT relkind FROM pg_class WHERE relname = 'organization_auditlog'")
        assert cursor.fetchone()[0] == "p"  # partitioned
        # Every row copied; the 400-day-old one went to DEFAULT.
        assert AuditLog.objects.count() == before
        cursor.execute("SELECT count(*) FROM organization_auditlog_p_default")
        assert cursor.fetchone()[0] == 1
        # The application writes through Django as before.
        AuditLog.objects.create(user=a.admin, action="READ", resource="labs", resource_id="", endpoint="/api/z/")
        # A month's query touches one partition.
        month = today.replace(day=1)
        cursor.execute(
            "EXPLAIN SELECT * FROM organization_auditlog WHERE timestamp >= %s AND timestamp < %s",
            [month, partitioning._next_month(month)],
        )
        plan = "\n".join(row[0] for row in cursor.fetchall())
        assert f"organization_auditlog_p_{month:%Y_%m}" in plan and "_default" not in plan
        # RLS through the parent: each hospital its own rows, none unscoped;
        # a partition read directly: nothing at all.
        role = probe_role(cursor)
        assert count_as(cursor, role, "organization_auditlog", org=a.org.id) == 3
        assert count_as(cursor, role, "organization_auditlog", org=b.org.id) == 1
        assert count_as(cursor, role, "organization_auditlog") == 0
        assert count_as(cursor, role, f"organization_auditlog_p_{month:%Y_%m}", org=a.org.id) == 0
        # Monthly upkeep creates the coming partitions idempotently.
        for statement in partitioning.next_months_ddl("organization_auditlog", today=today, months_ahead=2):
            cursor.execute(statement)
        cursor.execute("SELECT count(*) FROM pg_inherits WHERE inhparent = 'organization_auditlog'::regclass")
        assert cursor.fetchone()[0] == 4  # default + this month + 2 ahead


@pytest.mark.django_db
def test_the_command_prints_the_plan_and_never_runs_it(capsys):
    call_command("partition_plan", "--estimate")
    out = capsys.readouterr().out
    assert "monitoring_vitalreading (recorded_at)" in out and "blocked: referenced by" in out
    call_command("partition_plan", "--ddl", "alerts_alertevent")
    ddl = capsys.readouterr().out
    assert ddl.startswith("BEGIN;") and "PARTITION BY RANGE (created_at)" in ddl
    with connection.cursor() as cursor:
        cursor.execute("SELECT relkind FROM pg_class WHERE relname = 'alerts_alertevent'")
        assert cursor.fetchone()[0] == "r"  # untouched
