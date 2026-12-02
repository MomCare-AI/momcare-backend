"""Phase 13, step 3 of 3 for alerts: the RLS policies read the derived column
(see ``monitoring.0025``). Alert events no longer join four tables per row."""

from django.db import migrations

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

ALERT_CHAIN = """EXISTS (
            SELECT 1 FROM patients_pregnancy pr
            JOIN patients_patient p ON p.id = pr.patient_id
            JOIN locations_location l ON l.id = p.location_id
            WHERE pr.id = alerts_alert.pregnancy_id
              AND l.organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
        ) OR current_setting('app.rls_bypass', true) = 'on'"""

EVENT_CHAIN = """EXISTS (
            SELECT 1 FROM alerts_alert a
            JOIN patients_pregnancy pr ON pr.id = a.pregnancy_id
            JOIN patients_patient p ON p.id = pr.patient_id
            JOIN locations_location l ON l.id = p.location_id
            WHERE a.id = alerts_alertevent.alert_id
              AND l.organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
        ) OR current_setting('app.rls_bypass', true) = 'on'"""


def _swap(table: str, using: str) -> list[str]:
    return [
        f"DROP POLICY IF EXISTS tenant_isolation ON {table};",
        f"CREATE POLICY tenant_isolation ON {table} USING ({using});",
    ]


class Migration(migrations.Migration):
    dependencies = [
        ("alerts", "0007_tenant_column_backfill"),
        ("monitoring", "0025_tenant_column_policies"),
    ]

    operations = [
        migrations.RunSQL(
            _swap("alerts_alert", DIRECT) + _swap("alerts_alertevent", DIRECT),
            reverse_sql=_swap("alerts_alert", ALERT_CHAIN) + _swap("alerts_alertevent", EVENT_CHAIN),
        ),
    ]
