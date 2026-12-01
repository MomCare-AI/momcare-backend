"""Row-Level Security for the Phase 6 media tables.

Same fail-closed design and bypass path as organization/0006 (see its
docstring for why NULLIF / SET LOCAL / FORCE are each necessary). Scoped on
each table's own ``organization_id``. A row with no organization (her own
pre-hospital upload, media only) matches no tenant session: only the
``bypass_rls()`` paths that filter on her own account reach it.
"""

from django.db import migrations

_TABLES = [
    "media_mediaasset",
    "media_documentextraction",
]

_USING = "organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid"

_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"


def _enable_sql() -> str:
    condition = f"({_USING}) OR {_BYPASS}"
    statements = []
    for table in _TABLES:
        statements += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY tenant_isolation ON {table} FOR ALL USING ({condition});",
        ]
    return "\n".join(statements)


def _disable_sql() -> str:
    statements = []
    for table in _TABLES:
        statements += [
            f"DROP POLICY IF EXISTS tenant_isolation ON {table};",
            f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
        ]
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [
        ("media", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
