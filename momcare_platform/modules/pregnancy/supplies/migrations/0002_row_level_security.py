"""Row-Level Security for supplies (Phase 22, design N3 / X13).

Both tables belong to the NGO tenant: ``ngo_id = app.current_ngo_id``,
fail-closed (an unset variable reads zero rows), plus the sanctioned bypass;
the settings are read through scalar subqueries (one evaluation per
statement, Phase 13). A hospital session never sets the NGO variable, so it
reads none of an NGO's stock.

``supplies_stockmovement`` is the ledger stock on hand is summed from, so it
is append-only in the database too: UPDATE and DELETE are refused by
``momcare_refuse_change()``, even through the bypass. A mistake is an
``adjust`` movement that says why.
"""

from django.db import migrations

_NGO = "(SELECT NULLIF(current_setting('app.current_ngo_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"
_TABLES = ("supplies_supplyitem", "supplies_stockmovement")

ENABLE = "\n".join(
    f"""
ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {table} FOR ALL USING ((ngo_id = {_NGO}) OR {_BYPASS});
"""
    for table in _TABLES
)
ENABLE += """
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON supplies_stockmovement
    FOR EACH ROW EXECUTE FUNCTION momcare_refuse_change();
"""

DISABLE = "DROP TRIGGER IF EXISTS append_only ON supplies_stockmovement;\n"
DISABLE += "\n".join(
    f"""
DROP POLICY IF EXISTS tenant_isolation ON {table};
ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;
"""
    for table in _TABLES
)


class Migration(migrations.Migration):
    dependencies = [
        ("supplies", "0001_initial"),
        # momcare_refuse_change() is created there.
        ("organization", "0042_organization_decision_rls_append_only"),
    ]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
