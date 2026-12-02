"""Phase 13, step 3 of 3: the RLS policies read the derived column.

The old policy (``organization.0006``) and the new one admit exactly the same
rows as long as ``organization_id`` equals the chain's organization -- which
the trigger from ``0023`` guarantees on every write, and the cascade triggers
(``alerts.0006``) guarantee when a patient changes hospital. Still fail closed:
an unset ``app.current_org_id`` is NULL and ``organization_id = NULL`` is never
true. As before, the USING clause is also the WITH CHECK of every write.

Dropped and re-created in one transaction, so no request sees the table
without a policy (FORCE + ENABLE stay on: with no policy that would read zero
rows, not every row).
"""

from django.db import migrations

TABLES = ("monitoring_vitalreading", "monitoring_riskassessment")

# The settings are read through scalar subqueries: Postgres evaluates each once
# per statement (an InitPlan) instead of once per row. Same values, same
# fail-closed result (an unset variable is still NULL, and organization_id =
# NULL is never true). Measured in the Phase 13 design doc (EXPLAIN review):
# e.g. the live-alerts page 3.1 -> 0.5 ms, a 30-day hospital reading count
# 34 -> 20 ms, as a NOBYPASSRLS role on 84,000 readings.
DIRECT = (
    "organization_id = (SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid) "
    "OR (SELECT current_setting('app.rls_bypass', true)) = 'on'"
)


def _chain(table: str) -> str:
    return f"""EXISTS (
            SELECT 1 FROM patients_pregnancy pr
            JOIN patients_patient p ON p.id = pr.patient_id
            JOIN locations_location l ON l.id = p.location_id
            WHERE pr.id = {table}.pregnancy_id
              AND l.organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
        ) OR current_setting('app.rls_bypass', true) = 'on'"""


def _swap(table: str, using: str) -> list[str]:
    return [
        f"DROP POLICY IF EXISTS tenant_isolation ON {table};",
        f"CREATE POLICY tenant_isolation ON {table} USING ({using});",
    ]


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0024_tenant_column_backfill")]

    operations = [
        migrations.RunSQL(
            [sql for table in TABLES for sql in _swap(table, DIRECT)],
            reverse_sql=[sql for table in TABLES for sql in _swap(table, _chain(table))],
        ),
    ]
