"""Row-Level Security for the support desk (Phase 20, design 4.1).

- ``support_supportticket``: fail-closed on the requester's tenant -- the
  hospital (``app.current_org_id``) or the NGO (``app.current_ngo_id``) the
  row names -- plus the console's sanctioned bypass. A hospital session never
  reads an NGO's ticket and vice versa (an NGO session never sets the hospital
  variable).
- ``support_supportmessage``: the same, **and never an internal note**
  (``is_internal``): a console note between platform admins is readable only
  through the bypass, whatever the application asks for.
- Messages are append-only in the database: DELETE is refused, and an UPDATE
  is allowed only as the platform team's redaction -- the body replaced, the
  redaction stamped, once -- with every other column unchanged.

Announcements and their dismissals carry no tenant data (platform content and a
user's own choice): no RLS, like ``guidance_pregnancytip``.
"""

from django.db import migrations

_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_NGO = "(SELECT NULLIF(current_setting('app.current_ngo_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"
_TENANT = f"((organization_id = {_ORG}) OR (ngo_id = {_NGO}))"

ENABLE = f"""
ALTER TABLE support_supportticket ENABLE ROW LEVEL SECURITY;
ALTER TABLE support_supportticket FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON support_supportticket FOR ALL USING ({_TENANT} OR {_BYPASS});

ALTER TABLE support_supportmessage ENABLE ROW LEVEL SECURITY;
ALTER TABLE support_supportmessage FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON support_supportmessage FOR ALL
    USING (({_TENANT} AND NOT is_internal) OR {_BYPASS});

CREATE OR REPLACE FUNCTION support_message_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'support messages are never deleted' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.redacted_at IS NOT NULL
       OR NEW.redacted_at IS NULL
       OR (to_jsonb(NEW) - 'body' - 'redacted_at' - 'redacted_by_id' - 'redaction_reason')
          IS DISTINCT FROM (to_jsonb(OLD) - 'body' - 'redacted_at' - 'redacted_by_id' - 'redaction_reason') THEN
        RAISE EXCEPTION 'support messages are append-only (only a redaction may replace a body, once)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON support_supportmessage
    FOR EACH ROW EXECUTE FUNCTION support_message_guard();
"""

DISABLE = """
DROP TRIGGER IF EXISTS append_only ON support_supportmessage;
DROP FUNCTION IF EXISTS support_message_guard();
DROP POLICY IF EXISTS tenant_isolation ON support_supportmessage;
ALTER TABLE support_supportmessage NO FORCE ROW LEVEL SECURITY;
ALTER TABLE support_supportmessage DISABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON support_supportticket;
ALTER TABLE support_supportticket NO FORCE ROW LEVEL SECURITY;
ALTER TABLE support_supportticket DISABLE ROW LEVEL SECURITY;
"""


class Migration(migrations.Migration):
    dependencies = [("support", "0001_initial")]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
