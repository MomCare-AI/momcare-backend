"""Row-Level Security and append-only guards for the Phase 11 transfer tables.

Same fail-closed design and bypass path as organization/0006 (see its
docstring for why NULLIF / SET LOCAL / FORCE are each necessary).

- ``transfers_patienttransfer``: visible to exactly the two hospitals in it --
  the policy admits ``from_organization_id`` *or* ``to_organization_id``. A
  third hospital, an NGO session or a session with nothing set sees no row.
- ``transfers_patienttransferevent``: through its transfer (the same two).
- ``transfers_transferredpatientsnapshot`` / ``transfers_transfersnapshotitem``:
  the sender only, on each row's own ``organization_id`` (no join on the
  snapshot items, which are the big table).

The event, snapshot and snapshot-item tables are append-only in the database
too (the shared ``momcare_refuse_change`` trigger function from
organization/0042): the sender's history copy is frozen by construction, not
by convention.
"""

from django.db import migrations

_ORG = "NULLIF(current_setting('app.current_org_id', true), '')::uuid"
_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"

_POLICIES = [
    (
        "transfers_patienttransfer",
        f"from_organization_id = {_ORG} OR to_organization_id = {_ORG}",
    ),
    (
        "transfers_patienttransferevent",
        f"""EXISTS (
            SELECT 1 FROM transfers_patienttransfer t
            WHERE t.id = transfers_patienttransferevent.transfer_id
              AND (t.from_organization_id = {_ORG} OR t.to_organization_id = {_ORG})
        )""",
    ),
    ("transfers_transferredpatientsnapshot", f"organization_id = {_ORG}"),
    ("transfers_transfersnapshotitem", f"organization_id = {_ORG}"),
]

_APPEND_ONLY = [
    "transfers_patienttransferevent",
    "transfers_transferredpatientsnapshot",
    "transfers_transfersnapshotitem",
]

APPEND_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION momcare_refuse_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only: rows are never updated or deleted', TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END;
$$;
"""


def _enable_sql() -> str:
    statements = []
    for table, using in _POLICIES:
        statements += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY tenant_isolation ON {table} FOR ALL USING (({using}) OR {_BYPASS});",
        ]
    statements.append(APPEND_ONLY_FUNCTION)
    for table in _APPEND_ONLY:
        statements.append(
            f"CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION momcare_refuse_change();"
        )
    return "\n".join(statements)


def _disable_sql() -> str:
    statements = [f"DROP TRIGGER IF EXISTS append_only ON {table};" for table in _APPEND_ONLY]
    for table, _using in _POLICIES:
        statements += [
            f"DROP POLICY IF EXISTS tenant_isolation ON {table};",
            f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
        ]
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [
        ("transfers", "0001_initial"),
        ("organization", "0042_organization_decision_rls_append_only"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
