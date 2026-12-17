"""A content version's status moves only as the console moves it (review batch 61).

0002 froze the text once a version left ``draft`` but put no rule on the
status itself, so ``UPDATE ... SET status='draft'`` reopened an approved or
published version, its text could then be changed, and it could be set back
to ``published`` -- a consent text included, with wording nobody approved.
The guard now also refuses every status change the workflow never makes:

    draft -> submitted | rejected      submitted -> approved | rejected
    approved -> published              published -> retired (never a consent text)
    retired -> published (only a version that was approved)

Rows written straight into the database by INSERT are not checked here: the
per-read checks (``content.services.resolve*``) stay the backstop for those.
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
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
        (OLD.status = 'draft' AND NEW.status IN ('submitted', 'rejected'))
        OR (OLD.status = 'submitted' AND NEW.status IN ('approved', 'rejected'))
        OR (OLD.status = 'approved' AND NEW.status = 'published')
        OR (OLD.status = 'published' AND NEW.status = 'retired')
        OR (OLD.status = 'retired' AND NEW.status = 'published' AND OLD.approved_at IS NOT NULL)
    ) THEN
        RAISE EXCEPTION 'a content version cannot move from % to %', OLD.status, NEW.status
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$;
"""

# Back to 0002's function (the trigger itself is unchanged).
DISABLE = """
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
"""


class Migration(migrations.Migration):
    dependencies = [("content", "0002_versions_are_immutable")]

    operations = [migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE)]
