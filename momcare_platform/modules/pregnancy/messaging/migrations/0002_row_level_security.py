"""Row-Level Security and the append-only guard for ``messaging_caremessage``.

- RLS fail-closed on the row's own ``organization_id`` (her hospital when the
  message was written), plus the sanctioned bypass. Same form as
  ``clinical_tasks.0002``: settings read through scalar subqueries, one
  evaluation per statement (Phase 13).
- Never deleted, text never edited. A DELETE is refused; an UPDATE may change
  only ``organization_id`` (a transfer, should one ever move them), the read
  stamp, the handled stamps and ``updated_at`` -- and each stamp only once (a
  read or handled message cannot be "unread" or re-handled).
- Text 1..1000 characters, in the database as well as the serializer.
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"
_TABLE = "messaging_caremessage"
_MAY_CHANGE = (
    "ARRAY['organization_id', 'read_by_patient_at', 'handled_at', 'handled_by_id', 'handled_how', "
    "'handled_note', 'updated_at']"
)

ENABLE = f"""
ALTER TABLE {_TABLE} ADD CONSTRAINT caremsg_text_length CHECK (char_length(text) BETWEEN 1 AND 1000);

ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {_TABLE} FOR ALL USING ((organization_id = {_ORG}) OR {_BYPASS});

CREATE OR REPLACE FUNCTION momcare_care_message_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION '% is never deleted', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - {_MAY_CHANGE}) IS DISTINCT FROM (to_jsonb(OLD) - {_MAY_CHANGE}) THEN
        RAISE EXCEPTION '% is append-only: a message is never edited', TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.read_by_patient_at IS NOT NULL AND NEW.read_by_patient_at IS DISTINCT FROM OLD.read_by_patient_at THEN
        RAISE EXCEPTION '%: a read message stays read', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.handled_at IS NOT NULL AND (
        NEW.handled_at, NEW.handled_by_id, NEW.handled_how, NEW.handled_note
    ) IS DISTINCT FROM (
        OLD.handled_at, OLD.handled_by_id, OLD.handled_how, OLD.handled_note
    ) THEN
        RAISE EXCEPTION '%: a handled message stays handled', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {_TABLE}
    FOR EACH ROW EXECUTE FUNCTION momcare_care_message_guard();
"""

DISABLE = f"""
DROP TRIGGER IF EXISTS append_only ON {_TABLE};
DROP FUNCTION IF EXISTS momcare_care_message_guard();
DROP POLICY IF EXISTS tenant_isolation ON {_TABLE};
ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} DISABLE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS caremsg_text_length;
"""


class Migration(migrations.Migration):
    dependencies = [("messaging", "0001_initial")]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
