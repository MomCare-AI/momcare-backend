"""Content versions are immutable once submitted, and never deleted (Phase 20).

The API only edits a draft; this trigger makes the rule hold for every other
path too (a queryset ``.update()``, Django admin, a raw query):

- DELETE is refused (records are never physically deleted);
- once a version has left ``draft``, its ``kind``, ``key``, ``number``,
  ``payload`` and ``label`` can never change -- only its workflow columns move;
- a published **consent text** can never leave ``published`` (a woman may have
  agreed to those exact words; a new wording is a new version).

No RLS (design 4.1): platform content, the same for every hospital, written
only through the console.
"""

from django.db import migrations

ENABLE = """
CREATE OR REPLACE FUNCTION content_version_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'content versions are never deleted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.status <> 'draft' AND (
        NEW.kind IS DISTINCT FROM OLD.kind
        OR NEW.key IS DISTINCT FROM OLD.key
        OR NEW.number IS DISTINCT FROM OLD.number
        OR NEW.payload IS DISTINCT FROM OLD.payload
        OR NEW.label IS DISTINCT FROM OLD.label
    ) THEN
        RAISE EXCEPTION 'a content version is immutable once submitted; create a new version'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.kind = 'consent_text' AND OLD.status = 'published' AND NEW.status <> 'published' THEN
        RAISE EXCEPTION 'a published consent text is never withdrawn'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER content_version_guard BEFORE UPDATE OR DELETE ON content_contentversion
    FOR EACH ROW EXECUTE FUNCTION content_version_guard();
"""

DISABLE = """
DROP TRIGGER IF EXISTS content_version_guard ON content_contentversion;
DROP FUNCTION IF EXISTS content_version_guard();
"""


class Migration(migrations.Migration):
    dependencies = [("content", "0001_initial")]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
