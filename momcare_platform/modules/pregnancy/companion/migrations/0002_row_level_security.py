"""Row-Level Security for her app's companion tables (Phase 19).

Fail-closed on each row's own ``organization_id`` (copied from her patient when
written; moved with her record on a transfer), plus the sanctioned bypass. Same
form as ``delivery.0002``: settings read through scalar subqueries, one
evaluation per statement (Phase 13).

``companion_birthplan`` may have a NULL ``organization_id`` (her draft before
enrolment): such a row matches no hospital session and is read only by her own
views under the bypass, filtered on her account -- the EmergencyContact
pattern.
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"
_TABLES = ("companion_fetalmovementlog", "companion_contractionsession", "companion_birthplan")

ENABLE = "\n".join(
    f"""
ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {table} FOR ALL USING ((organization_id = {_ORG}) OR {_BYPASS});
"""
    for table in _TABLES
)

DISABLE = "\n".join(
    f"""
DROP POLICY IF EXISTS tenant_isolation ON {table};
ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;
"""
    for table in _TABLES
)


class Migration(migrations.Migration):
    dependencies = [("companion", "0001_initial")]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
