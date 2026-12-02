"""Row-Level Security for the band programme (Phase 10A).

Fail-closed on ``app.current_ngo_id`` (see ``ngo.0002``). ``bands_bandapplication``
also admits the hospital that made the application (``organization_id =
app.current_org_id``), so a hospital sees its own submissions -- and only those.
Her own applications are read by her app under ``bypass_rls()`` filtered on her
account, like every pre-enrolment self-service view.

``bands_bandevent`` is append-only in the database too (the shared
``momcare_refuse_change()`` trigger from organization 0042).
"""

from django.db import migrations

ORG = "NULLIF(current_setting('app.current_org_id', true), '')::uuid"
NGO = "NULLIF(current_setting('app.current_ngo_id', true), '')::uuid"
BYPASS = "current_setting('app.rls_bypass', true) = 'on'"

_POLICIES = [
    ("bands_bandapplication", f"(ngo_id = {NGO}) OR (organization_id = {ORG})"),
    ("bands_bandloan", f"ngo_id = {NGO}"),
    ("bands_bandevent", f"ngo_id = {NGO}"),
    ("bands_ngotask", f"ngo_id = {NGO}"),
]


def _enable_sql() -> str:
    statements = []
    for table, using in _POLICIES:
        statements += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY ngo_isolation ON {table} FOR ALL USING (({using}) OR {BYPASS});",
        ]
    statements.append(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON bands_bandevent "
        "FOR EACH ROW EXECUTE FUNCTION momcare_refuse_change();"
    )
    return "\n".join(statements)


def _disable_sql() -> str:
    statements = ["DROP TRIGGER IF EXISTS append_only ON bands_bandevent;"]
    for table, _using in _POLICIES:
        statements += [
            f"DROP POLICY IF EXISTS ngo_isolation ON {table};",
            f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
        ]
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [
        ("bands", "0001_initial"),
        ("organization", "0042_organization_decision_rls_append_only"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
