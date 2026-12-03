"""Row-Level Security for ``reports_patientprintout`` (Phase 18).

Fail-closed on the row's own ``organization_id`` (her hospital when the
printout was asked for; kept with that hospital on a transfer), plus the
sanctioned bypass the build task runs under. The ``visits.0002`` form.
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"
_TABLE = "reports_patientprintout"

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
    dependencies = [("reports", "0004_patient_printout")]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
