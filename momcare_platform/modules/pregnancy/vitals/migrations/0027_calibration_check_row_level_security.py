"""Row-Level Security for ``monitoring_devicecalibrationcheck`` (Phase 15).

Same fail-closed form as ``nutrition.0002``: a check is visible only in a
session whose ``app.current_org_id`` is the hospital that took the cuff
measurement, or under the sanctioned bypass (the platform admin's
per-model report). The settings are read through scalar subqueries (Phase 13):
one evaluation per statement, not per row.

``monitoring_devicemodelvalidation`` gets no policy on purpose: like the band
catalogue it is platform reference data (aggregate evidence, no hospital or
patient in it).
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"
_TABLE = "monitoring_devicecalibrationcheck"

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
    dependencies = [("monitoring", "0026_phase15_band_versions_calibration")]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
