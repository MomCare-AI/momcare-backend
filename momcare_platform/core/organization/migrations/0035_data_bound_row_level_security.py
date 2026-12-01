"""Row-Level Security for the Phase 3 data-bound tables.

Same fail-closed design and bypass path as 0006/0022; see 0006's docstring for
why NULLIF / SET LOCAL / FORCE are each necessary. Both tables carry
``organization_id`` directly (a location- or patient-level bound keeps its
hospital's id too), so the policy needs no join.
"""

from django.db import migrations

_TABLES = ("monitoring_databound", "monitoring_databoundchange")

_USING = "organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid"

_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"


def _enable_sql() -> str:
    condition = f"({_USING}) OR {_BYPASS}"
    statements = []
    for table in _TABLES:
        statements.extend(
            [
                f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
                f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
                f"CREATE POLICY tenant_isolation ON {table} FOR ALL USING ({condition});",
            ],
        )
    return "\n".join(statements)


def _disable_sql() -> str:
    statements = []
    for table in _TABLES:
        statements.extend(
            [
                f"DROP POLICY IF EXISTS tenant_isolation ON {table};",
                f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
                f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
            ],
        )
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [
        ("organization", "0034_organization_admin1_organization_admin2_and_more"),
        ("monitoring", "0018_backfill_phase3_fields"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
