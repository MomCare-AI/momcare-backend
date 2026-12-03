"""Row-Level Security for the Phase 17 task and handover tables.

Fail-closed on each row's own ``organization_id`` (the hospital whose staff
wrote it), plus the sanctioned bypass. Same form as ``visits.0002``. The
branch-level narrowing for location-scoped roles is the application's
(``clinical_tasks.services``): RLS is the hospital boundary.
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"
_TABLES = ("clinical_tasks_clinicaltask", "clinical_tasks_shifthandover", "clinical_tasks_handoveritem")


def _enable() -> str:
    statements = []
    for table in _TABLES:
        statements += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY tenant_isolation ON {table} FOR ALL USING ((organization_id = {_ORG}) OR {_BYPASS});",
        ]
    return "\n".join(statements)


def _disable() -> str:
    statements = []
    for table in _TABLES:
        statements += [
            f"DROP POLICY IF EXISTS tenant_isolation ON {table};",
            f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
        ]
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [("clinical_tasks", "0001_initial")]

    operations = [migrations.RunSQL(sql=_enable(), reverse_sql=_disable())]
