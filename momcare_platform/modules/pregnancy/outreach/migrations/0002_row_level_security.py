"""Row-Level Security for camps, programmes and beneficiaries (Phase 10B).

Fail-closed on ``app.current_ngo_id`` (see ``ngo.0002``): an NGO sees only its
own rows, a hospital session none. Her app lists upcoming camps of verified
NGOs through ``bypass_rls()``, filtered in the view (the area-directory
pattern of Phase 10A).
"""

from django.db import migrations

NGO = "NULLIF(current_setting('app.current_ngo_id', true), '')::uuid"
BYPASS = "current_setting('app.rls_bypass', true) = 'on'"

_TABLES = (
    "outreach_healthcamp",
    "outreach_healthcampcoordinator",
    "outreach_programme",
    "outreach_beneficiary",
)


def _enable_sql() -> str:
    statements = []
    for table in _TABLES:
        statements += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY ngo_isolation ON {table} FOR ALL USING ((ngo_id = {NGO}) OR {BYPASS});",
        ]
    return "\n".join(statements)


def _disable_sql() -> str:
    statements = []
    for table in _TABLES:
        statements += [
            f"DROP POLICY IF EXISTS ngo_isolation ON {table};",
            f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
        ]
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [
        ("outreach", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
