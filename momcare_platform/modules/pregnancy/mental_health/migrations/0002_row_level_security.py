"""Row-Level Security and the append-only guard for the screening tables (Phase 18).

- RLS fail-closed on each row's own ``organization_id`` (copied from her patient
  when the row is written; moved with her record on a transfer), plus the
  sanctioned bypass -- the ``visits.0002`` form.
- Append-only in the database: her answers and a clinician's follow-up are
  never changed or deleted; the one UPDATE allowed is of ``organization_id``,
  the move a patient transfer makes (``momcare_refuse_change_except_tenant()``,
  first created by ``reminders.0002`` and re-declared here so this migration
  stands on its own).
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"
_TABLES = ("mental_health_mentalhealthscreening", "mental_health_screeningfollowup")

FUNCTION = """
CREATE OR REPLACE FUNCTION momcare_refuse_change_except_tenant() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE'
       OR (to_jsonb(NEW) - 'organization_id') IS DISTINCT FROM (to_jsonb(OLD) - 'organization_id') THEN
        RAISE EXCEPTION '% is append-only: rows are never changed or deleted (a transfer may move them)',
            TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$;
"""

ENABLE = FUNCTION + "\n".join(
    f"""
ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {table} FOR ALL USING ((organization_id = {_ORG}) OR {_BYPASS});
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {table}
    FOR EACH ROW EXECUTE FUNCTION momcare_refuse_change_except_tenant();
"""
    for table in _TABLES
)

DISABLE = "\n".join(
    f"""
DROP TRIGGER IF EXISTS append_only ON {table};
DROP POLICY IF EXISTS tenant_isolation ON {table};
ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;
ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;
"""
    for table in _TABLES
)


class Migration(migrations.Migration):
    dependencies = [("mental_health", "0001_initial")]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
