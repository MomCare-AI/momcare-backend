"""Row-Level Security and an append-only guard for OrganizationDecision (Phase 9).

RLS: the same fail-closed design and bypass path as 0006 (see its docstring
for why NULLIF / SET LOCAL / FORCE are each necessary), scoped on the table's
own ``organization_id``. Only the platform admin (under ``bypass_rls()``)
reads it today; a hospital session could only ever see its own rows.

Append-only: a trigger refuses every UPDATE and DELETE, so the review history
cannot be rewritten by a queryset ``.update()``, raw SQL or a future form --
not only by the model's own ``save()``/``delete()`` guard. The trigger
function is shared with the platform audit log (platform_admin 0002), hence
``CREATE OR REPLACE``.
"""

from django.db import migrations

_TABLE = "organization_organizationdecision"

_USING = "organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid"

_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"

APPEND_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION momcare_refuse_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only: rows are never updated or deleted', TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END;
$$;
"""


def append_only_sql(table: str) -> str:
    return (
        f"CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION momcare_refuse_change();"
    )


def _enable_sql() -> str:
    condition = f"({_USING}) OR {_BYPASS}"
    return "\n".join(
        [
            f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY tenant_isolation ON {_TABLE} FOR ALL USING ({condition});",
            APPEND_ONLY_FUNCTION,
            append_only_sql(_TABLE),
        ],
    )


def _disable_sql() -> str:
    return "\n".join(
        [
            f"DROP TRIGGER IF EXISTS append_only ON {_TABLE};",
            f"DROP POLICY IF EXISTS tenant_isolation ON {_TABLE};",
            f"ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY;",
            f"ALTER TABLE {_TABLE} DISABLE ROW LEVEL SECURITY;",
        ],
    )


class Migration(migrations.Migration):
    dependencies = [
        ("organization", "0041_organization_decision_and_license_document"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
