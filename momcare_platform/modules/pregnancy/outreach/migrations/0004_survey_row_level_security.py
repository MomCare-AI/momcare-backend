"""Row-Level Security for feedback surveys (Phase 21, design N8).

Fail-closed on ``app.current_ngo_id`` (settings through scalar subqueries,
Phase 13), plus the sanctioned bypass: her app reads open surveys and stores
her answers under the bypass, filtered on her linked community record. A
hospital session reads none. Responses are append-only in the database.
"""

from django.db import migrations

_NGO = "(SELECT NULLIF(current_setting('app.current_ngo_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"
_TABLES = ("outreach_survey", "outreach_surveyresponse")

ENABLE = (
    "\n".join(
        f"""
ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
CREATE POLICY ngo_isolation ON {table} FOR ALL USING ((ngo_id = {_NGO}) OR {_BYPASS});
"""
        for table in _TABLES
    )
    + """
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON outreach_surveyresponse
    FOR EACH ROW EXECUTE FUNCTION momcare_refuse_change();
"""
)

DISABLE = "DROP TRIGGER IF EXISTS append_only ON outreach_surveyresponse;\n" + "\n".join(
    f"""
DROP POLICY IF EXISTS ngo_isolation ON {table};
ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;
"""
    for table in _TABLES
)


class Migration(migrations.Migration):
    dependencies = [
        ("outreach", "0003_surveys"),
        ("organization", "0042_organization_decision_rls_append_only"),
    ]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
