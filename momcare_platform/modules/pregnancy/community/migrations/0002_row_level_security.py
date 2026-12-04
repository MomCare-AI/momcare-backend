"""Row-Level Security for NGO field work (Phase 21, design 4.1 / X13).

Fail-closed on each table's tenant variable, plus the sanctioned bypass; the
settings are read through scalar subqueries (one evaluation per statement,
Phase 13).

- The NGO's own tables (members, consent and its history, checklists, home
  visits, screenings): ``ngo_id = app.current_ngo_id``. A hospital session
  never sets that variable, so it reads none of them -- the NGO's register is
  not hospital data.
- ``communityreferral``: exactly its two tenants -- the NGO that sent it and
  the hospital it was sent to (the ``CoordinationNote`` pattern).
- ``communityreferralevent``: whoever can see its referral (the subquery runs
  under the referral's own policy, so it cannot widen anything).
- ``communityreferrallink``: **hospital only** (``app.current_org_id``): which
  patient a referral became. No NGO session can read it.

Append-only in the database: consent events, screenings, referral events and
referral links refuse UPDATE and DELETE (``momcare_refuse_change()``, even
through the bypass). A home visit refuses DELETE, and an UPDATE unless it is
the de-identification that follows a withdrawn consent: its notes emptied, its
check-in coordinates cleared and ``deidentified_at`` stamped, once, every other
column unchanged.
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_NGO = "(SELECT NULLIF(current_setting('app.current_ngo_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"

_NGO_TABLES = (
    "community_communitymember",
    "community_communityconsent",
    "community_communityconsentevent",
    "community_visitchecklist",
    "community_homevisit",
    "community_screeningresult",
)
_POLICIES = [
    *((table, f"ngo_id = {_NGO}") for table in _NGO_TABLES),
    ("community_communityreferral", f"(ngo_id = {_NGO}) OR (to_organization_id = {_ORG})"),
    (
        "community_communityreferralevent",
        "EXISTS (SELECT 1 FROM community_communityreferral r WHERE r.id = community_communityreferralevent.referral_id)",
    ),
    ("community_communityreferrallink", f"organization_id = {_ORG}"),
]
_APPEND_ONLY = (
    "community_communityconsentevent",
    "community_screeningresult",
    "community_communityreferralevent",
    "community_communityreferrallink",
)

ENABLE = "\n".join(
    f"""
ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {table} FOR ALL USING (({using}) OR {_BYPASS});
"""
    for table, using in _POLICIES
)
ENABLE += "\n".join(
    f"""
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {table}
    FOR EACH ROW EXECUTE FUNCTION momcare_refuse_change();
"""
    for table in _APPEND_ONLY
)
ENABLE += """
CREATE OR REPLACE FUNCTION community_home_visit_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'home visits are never deleted' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.deidentified_at IS NOT NULL
       OR NEW.deidentified_at IS NULL
       OR NEW.notes <> ''
       OR NEW.checkin_latitude IS NOT NULL
       OR NEW.checkin_longitude IS NOT NULL
       OR (to_jsonb(NEW) - 'notes' - 'checkin_latitude' - 'checkin_longitude' - 'deidentified_at')
          IS DISTINCT FROM (to_jsonb(OLD) - 'notes' - 'checkin_latitude' - 'checkin_longitude' - 'deidentified_at')
    THEN
        RAISE EXCEPTION 'home visits are immutable once synced (only de-identification may clear them, once)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER immutable_once_synced BEFORE UPDATE OR DELETE ON community_homevisit
    FOR EACH ROW EXECUTE FUNCTION community_home_visit_guard();
"""

DISABLE = """
DROP TRIGGER IF EXISTS immutable_once_synced ON community_homevisit;
DROP FUNCTION IF EXISTS community_home_visit_guard();
"""
DISABLE += "\n".join(f"DROP TRIGGER IF EXISTS append_only ON {table};" for table in _APPEND_ONLY)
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
        ("community", "0001_initial"),
        # momcare_refuse_change() is created there.
        ("organization", "0042_organization_decision_rls_append_only"),
    ]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
