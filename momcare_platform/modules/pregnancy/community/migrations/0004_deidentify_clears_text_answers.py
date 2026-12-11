"""De-identification also empties a visit's checklist text answers.

A checklist text answer (up to 200 characters) is free text about her like the
visit's notes, but the guard trigger (0002) let the one de-identifying update
change only the notes and the check-in coordinates. This replaces the function
so that same update may also change ``answers``; everything else is unchanged:
a visit is still immutable once synced, and de-identified once.
"""

from django.db import migrations


def _guard(changeable: list[str]) -> str:
    minus = " - ".join(f"'{column}'" for column in changeable)
    return f"""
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
       OR (to_jsonb(NEW) - {minus}) IS DISTINCT FROM (to_jsonb(OLD) - {minus})
    THEN
        RAISE EXCEPTION 'home visits are immutable once synced (only de-identification may clear them, once)'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$;
"""


_BEFORE = ["notes", "checkin_latitude", "checkin_longitude", "deidentified_at"]


class Migration(migrations.Migration):
    dependencies = [("community", "0003_camp_screening")]

    operations = [migrations.RunSQL(_guard([*_BEFORE, "answers"]), reverse_sql=_guard(_BEFORE))]
