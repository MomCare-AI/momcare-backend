"""Row-Level Security for emergency contacts (Phase 7).

Same fail-closed design and bypass path as organization/0006 (see its
docstring for why NULLIF / SET LOCAL / FORCE are each necessary). Scoped on
the row's own ``organization_id``: the patient's hospital, or null for a
woman's contacts kept in her app before enrolment, which match no hospital
session (only her own ``bypass_rls()`` views, filtered on her account, read
them).
"""

from django.db import migrations

_TABLES = ("patients_emergencycontact",)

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
        ("patients", "0027_emergency_contact"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
