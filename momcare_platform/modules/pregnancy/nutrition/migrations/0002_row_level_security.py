"""Row-Level Security for the Phase 14 nutrition tables.

Same fail-closed form as ``symptoms.0002`` / ``privacy.0002``: a row is visible
only in a session whose ``app.current_org_id`` is the row's hospital (copied
from her patient when the row is written), or under the sanctioned bypass.
The settings are read through scalar subqueries (Phase 13): one evaluation per
statement, not per row.
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"

_TABLES = ("nutrition_mealentry", "nutrition_mealphoto")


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
    dependencies = [("nutrition", "0001_initial")]

    operations = [migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql())]
