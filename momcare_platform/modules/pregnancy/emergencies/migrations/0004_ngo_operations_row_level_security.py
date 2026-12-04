"""Row-Level Security for the Phase 22 emergency tables (design N4 / N7 / X13).

Fail-closed on the tenant variables, settings read through scalar subqueries
(Phase 13), plus the sanctioned bypass:

- ``crewshift``, ``trainingrecord``: their NGO only.
- ``ambulanceposition`` (live GPS fixes): **only while her location is shared**
  -- the owning NGO through an active access grant on the case (the same test
  as her contact row: not revoked, not past ``expires_at``), and the case's
  hospital while the vehicle is committed to it (dispatched, en route,
  arrived). After the case closes or is cancelled no tenant session reads a
  fix, so the last points near her home are never a back door to her location.
  A new fix must meet the same test (USING doubles as the INSERT check), so a
  position for a case without a live grant is refused by the database too.

Positions are append-only: UPDATE is always refused; DELETE only through the
bypass (``prune_ambulance_positions``, the retention sweep) -- a tenant session
can never remove a fix.
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_NGO = "(SELECT NULLIF(current_setting('app.current_ngo_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"

_POSITION = "emergencies_ambulanceposition"
_POLICIES = [
    ("emergencies_crewshift", f"ngo_id = {_NGO}"),
    ("emergencies_trainingrecord", f"ngo_id = {_NGO}"),
    (
        _POSITION,
        f"(ngo_id = {_NGO} AND EXISTS (SELECT 1 FROM emergencies_emergencyaccessgrant g "
        f"WHERE g.case_id = {_POSITION}.case_id AND g.ngo_id = {_NGO} "
        "AND g.revoked_at IS NULL AND g.expires_at > now())) "
        f"OR EXISTS (SELECT 1 FROM emergencies_emergencycase c WHERE c.id = {_POSITION}.case_id "
        f"AND c.organization_id = {_ORG} AND c.status IN ('dispatched', 'en_route', 'arrived'))",
    ),
]

ENABLE = "\n".join(
    f"""
ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {table} FOR ALL USING (({using}) OR {_BYPASS});
"""
    for table, using in _POLICIES
)
ENABLE += f"""
CREATE OR REPLACE FUNCTION emergencies_position_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'ambulance positions are append-only' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF COALESCE(current_setting('app.rls_bypass', true), '') <> 'on' THEN
        RAISE EXCEPTION 'ambulance positions are removed only by the retention sweep'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN OLD;
END;
$$;
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {_POSITION}
    FOR EACH ROW EXECUTE FUNCTION emergencies_position_guard();
"""

DISABLE = f"""
DROP TRIGGER IF EXISTS append_only ON {_POSITION};
DROP FUNCTION IF EXISTS emergencies_position_guard();
"""
DISABLE += "\n".join(
    f"""
DROP POLICY IF EXISTS tenant_isolation ON {table};
ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;
"""
    for table, _using in _POLICIES
)


class Migration(migrations.Migration):
    dependencies = [
        ("emergencies", "0003_ngo_operations"),
    ]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
