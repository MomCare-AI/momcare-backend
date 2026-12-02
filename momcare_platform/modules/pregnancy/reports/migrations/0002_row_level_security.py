"""Row-Level Security for report exports and population insights (Phase 12).

Same fail-closed design and bypass path as organization/0006: each row is
visible only in a session whose ``app.current_org_id`` is the row's hospital
(an unset variable matches nothing; an NGO session never sets it). The views
narrow further to the one person a row belongs to; the export worker and the
insight job load rows by id under ``bypass_rls()``.
"""

from django.db import migrations

_ORG = "NULLIF(current_setting('app.current_org_id', true), '')::uuid"
_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"

_TABLES = ("reports_reportexport", "reports_populationinsight")


def _enable_sql() -> str:
    statements = []
    for table in _TABLES:
        statements += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY tenant_isolation ON {table} FOR ALL USING ((organization_id = {_ORG}) OR {_BYPASS});",
        ]
    return "\n".join(statements)


def _disable_sql() -> str:
    statements = []
    for table in _TABLES:
        statements += [
            f"DROP POLICY IF EXISTS tenant_isolation ON {table};",
            f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
        ]
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
