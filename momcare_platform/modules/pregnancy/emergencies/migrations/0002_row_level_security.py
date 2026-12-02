"""Row-Level Security for emergency transport (Phase 10B).

Fail-closed on both tenant variables (the NULLIF form of ``ngo.0002`` /
``organization.0006``). What each session sees:

- ``emergencycase``: its hospital (``organization_id``), the NGO that owns it,
  and -- only while it is still *requested* -- each NGO holding an undeclined
  offer for it. Accepting moves the status on, so every other NGO's view closes
  by this policy alone (D15).
- ``emergencycontact`` (her location and callback number): its case's hospital,
  and an NGO **only through an active access grant** (not revoked, not past
  ``expires_at``). Closing or cancelling the case revokes the grant, so access
  ends in the database (the hard data rule).
- ``emergencyaccessgrant``: its NGO, and the case's hospital (which revokes it
  when the hospital cancels).
- ``emergencyevent``: whoever can see its case (the subquery is itself under
  the case policy).
- ``emergencyoffer``, ``ambulance``, ``crewmember``: their NGO only.
- ``coordinationnote``: exactly its two tenants, the NGO and the hospital.

Subqueries in a policy run under the querying role's own policies, so none of
them can widen what a session sees. ``emergencyevent`` and ``coordinationnote``
are append-only in the database too (``momcare_refuse_change()``).
"""

from django.db import migrations

ORG = "NULLIF(current_setting('app.current_org_id', true), '')::uuid"
NGO = "NULLIF(current_setting('app.current_ngo_id', true), '')::uuid"
BYPASS = "current_setting('app.rls_bypass', true) = 'on'"

CASE = "emergencies_emergencycase"
_CASE_OF_HOSPITAL = (
    "EXISTS (SELECT 1 FROM emergencies_emergencycase c WHERE c.id = {table}.case_id AND c.organization_id = "
    + ORG
    + ")"
)

_POLICIES = [
    ("emergencies_ambulance", f"ngo_id = {NGO}"),
    ("emergencies_crewmember", f"ngo_id = {NGO}"),
    ("emergencies_emergencyoffer", f"ngo_id = {NGO}"),
    (
        CASE,
        f"(organization_id = {ORG}) OR (owner_ngo_id = {NGO}) OR "
        f"(status = 'requested' AND EXISTS (SELECT 1 FROM emergencies_emergencyoffer o "
        f"WHERE o.case_id = {CASE}.id AND o.ngo_id = {NGO} AND o.declined_at IS NULL))",
    ),
    (
        "emergencies_emergencyaccessgrant",
        f"(ngo_id = {NGO}) OR " + _CASE_OF_HOSPITAL.format(table="emergencies_emergencyaccessgrant"),
    ),
    (
        "emergencies_emergencycontact",
        _CASE_OF_HOSPITAL.format(table="emergencies_emergencycontact")
        + " OR EXISTS (SELECT 1 FROM emergencies_emergencyaccessgrant g "
        f"WHERE g.case_id = emergencies_emergencycontact.case_id AND g.ngo_id = {NGO} "
        "AND g.revoked_at IS NULL AND g.expires_at > now())",
    ),
    (
        "emergencies_emergencyevent",
        "EXISTS (SELECT 1 FROM emergencies_emergencycase c WHERE c.id = emergencies_emergencyevent.case_id)",
    ),
    ("emergencies_coordinationnote", f"(ngo_id = {NGO}) OR (organization_id = {ORG})"),
]
_APPEND_ONLY = ("emergencies_emergencyevent", "emergencies_coordinationnote")


def _enable_sql() -> str:
    statements = []
    for table, using in _POLICIES:
        statements += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY tenant_isolation ON {table} FOR ALL USING (({using}) OR {BYPASS});",
        ]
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
        ("emergencies", "0001_initial"),
        ("organization", "0042_organization_decision_rls_append_only"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
