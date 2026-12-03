"""Row-Level Security for ``visits_clinicalvisit`` (Phase 16).

Fail-closed on the row's own ``organization_id`` (copied from her patient when
the visit is written; moved with her record on a transfer), plus the
sanctioned bypass. Same form as ``vitals.0027``: settings read through scalar
subqueries, one evaluation per statement (Phase 13).
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"
_TABLE = "visits_clinicalvisit"

ENABLE = f"""
ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {_TABLE} FOR ALL USING ((organization_id = {_ORG}) OR {_BYPASS});
"""

DISABLE = f"""
DROP POLICY IF EXISTS tenant_isolation ON {_TABLE};
ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} DISABLE ROW LEVEL SECURITY;
"""


class Migration(migrations.Migration):
    dependencies = [("visits", "0001_initial")]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
