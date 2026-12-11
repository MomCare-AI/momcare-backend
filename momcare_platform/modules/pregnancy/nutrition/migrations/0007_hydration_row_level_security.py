"""Row-Level Security for her water log (11 Dec 2026).

The same fail-closed policy as ``nutrition.0002``: a row is visible only in a
session whose ``app.current_org_id`` is the row's hospital (copied from her
patient when the row is written), or under the sanctioned bypass. Settings are
read through scalar subqueries (Phase 13): one evaluation per statement.
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"

_TABLE = "nutrition_hydrationentry"

_ENABLE = f"""
ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {_TABLE} FOR ALL USING ((organization_id = {_ORG}) OR {_BYPASS});
"""

_DISABLE = f"""
DROP POLICY IF EXISTS tenant_isolation ON {_TABLE};
ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} DISABLE ROW LEVEL SECURITY;
"""


class Migration(migrations.Migration):
    dependencies = [("nutrition", "0006_hydrationentry")]

    operations = [migrations.RunSQL(sql=_ENABLE, reverse_sql=_DISABLE)]
