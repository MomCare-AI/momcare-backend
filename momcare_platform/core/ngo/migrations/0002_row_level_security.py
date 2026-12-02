"""Row-Level Security for the NGO tenant (Phase 10A).

The NGO twin of ``organization.0006``: the same fail-closed form (see its
docstring for why NULLIF, SET LOCAL and FORCE are each necessary), on a
*separate* session variable, ``app.current_ngo_id``, which only an NGO user's
request sets (``TenantAwareJWTAuthentication``). Hospital policies never read
it, and these never read ``app.current_org_id``: an NGO session sees no
hospital row and a hospital session sees no NGO row.

The public application form, the platform console and the area directory reach
these tables through ``bypass_rls()``, the existing sanctioned path.
"""

from django.db import migrations

NGO = "NULLIF(current_setting('app.current_ngo_id', true), '')::uuid"
BYPASS = "current_setting('app.rls_bypass', true) = 'on'"

_POLICIES = [
    ("ngo_ngo", f"id = {NGO}"),
    ("ngo_ngodocument", f"ngo_id = {NGO}"),
    ("ngo_ngoinforequest", f"ngo_id = {NGO}"),
    ("ngo_ngoservicearea", f"ngo_id = {NGO}"),
]


def _enable_sql() -> str:
    statements = []
    for table, using in _POLICIES:
        statements += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY ngo_isolation ON {table} FOR ALL USING (({using}) OR {BYPASS});",
        ]
    return "\n".join(statements)


def _disable_sql() -> str:
    statements = []
    for table, _using in _POLICIES:
        statements += [
            f"DROP POLICY IF EXISTS ngo_isolation ON {table};",
            f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
        ]
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [
        ("ngo", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
