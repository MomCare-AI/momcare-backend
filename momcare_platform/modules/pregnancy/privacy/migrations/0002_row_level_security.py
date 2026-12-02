"""Row-Level Security for the Phase 13 data-rights tables.

Same fail-closed form as ``reports.0002``: a row is visible only in a session
whose ``app.current_org_id`` is the row's hospital, or under the sanctioned
bypass. Her own endpoints (a pre-enrolment row has no hospital), the export
worker and the platform console read under ``bypass_rls()`` with an explicit
``user`` / ``organization IS NULL`` filter doing the security work.
"""

from django.db import migrations

_ORG = "NULLIF(current_setting('app.current_org_id', true), '')::uuid"
_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"

_TABLES = ("privacy_patientdataexport", "privacy_accountclosurerequest")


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
    dependencies = [("privacy", "0001_initial")]

    operations = [migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql())]
