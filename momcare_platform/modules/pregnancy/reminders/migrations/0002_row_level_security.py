"""Row-Level Security and the append-only guard for
``reminders_clinicalreminderaction`` (Phase 17).

- RLS fail-closed on the row's own ``organization_id`` (copied from her patient
  when the row is written; moved with her record on a transfer), plus the
  sanctioned bypass. Same form as ``visits.0002``: settings read through
  scalar subqueries, one evaluation per statement (Phase 13).
- Append-only in the database: a DELETE is refused, and so is an UPDATE of any
  column **except** ``organization_id`` -- the one change a patient transfer
  makes (``transfers.services._DENORMALISED``). The shared
  ``momcare_refuse_change()`` cannot be used as-is: it refuses every UPDATE,
  which would make her reminder history the one part of her record that could
  not follow her.
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"
_TABLE = "reminders_clinicalreminderaction"

ENABLE = f"""
ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {_TABLE} FOR ALL USING ((organization_id = {_ORG}) OR {_BYPASS});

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
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {_TABLE}
    FOR EACH ROW EXECUTE FUNCTION momcare_refuse_change_except_tenant();
"""

DISABLE = f"""
DROP TRIGGER IF EXISTS append_only ON {_TABLE};
DROP POLICY IF EXISTS tenant_isolation ON {_TABLE};
ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} DISABLE ROW LEVEL SECURITY;
"""


class Migration(migrations.Migration):
    dependencies = [("reminders", "0001_initial")]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
