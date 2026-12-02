"""Phase 13, step 1 of 3 for alerts: a database-derived ``organization_id`` on
alerts and alert events, and the cascade that keeps all four hot tables'
copies right when a patient changes hospital.

Same design as ``monitoring.0023`` (read it first): a ``BEFORE INSERT OR
UPDATE`` trigger always overwrites the column -- from the pregnancy chain for
``alerts_alert``, from the alert's own column for ``alerts_alertevent`` (one
lookup instead of four joins).

The cascade. The old policies followed the patient's *current* location, so
moving her moved every row by itself. A stored copy does not move unless told
to; a forgotten copy would leave her readings readable by the hospital she
left -- a leak the join-based policy could not have. So the database moves
them: ``AFTER UPDATE OF location_id ON patients_patient`` (when the new branch
is in another hospital) and ``AFTER UPDATE OF patient_id ON patients_pregnancy``
re-write the four tables' column for her pregnancies (each row re-derived by
its own trigger). Today only the Phase 11 transfer moves a patient between
hospitals, in ``bypass_rls()``; a hospital session cannot (the patient
policy's WITH CHECK refuses a branch of another hospital), and if one ever
tried, the cascaded UPDATE would fail its own policy check and roll the whole
change back.
"""

from django.db import migrations, models

import momcare_platform.core.common.fields

DERIVE_FROM_ALERT = """
CREATE OR REPLACE FUNCTION momcare_derive_org_from_alert() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    SELECT a.organization_id INTO NEW.organization_id
      FROM alerts_alert a
     WHERE a.id = NEW.alert_id;
    RETURN NEW;
END
$$;
"""

# Re-writes the copies for a set of pregnancies. ``SET organization_id =
# new_org`` is overwritten by each table's derive trigger anyway; the filter
# keeps rows that are already right from being re-written.
CASCADE = """
CREATE OR REPLACE FUNCTION momcare_cascade_tenant_columns(pregnancy_ids uuid[], new_org uuid) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE monitoring_vitalreading SET organization_id = new_org
     WHERE pregnancy_id = ANY(pregnancy_ids) AND organization_id IS DISTINCT FROM new_org;
    UPDATE monitoring_riskassessment SET organization_id = new_org
     WHERE pregnancy_id = ANY(pregnancy_ids) AND organization_id IS DISTINCT FROM new_org;
    UPDATE alerts_alert SET organization_id = new_org
     WHERE pregnancy_id = ANY(pregnancy_ids) AND organization_id IS DISTINCT FROM new_org;
    UPDATE alerts_alertevent e SET organization_id = new_org
      FROM alerts_alert a
     WHERE e.alert_id = a.id AND a.pregnancy_id = ANY(pregnancy_ids)
       AND e.organization_id IS DISTINCT FROM new_org;
END
$$;

CREATE OR REPLACE FUNCTION momcare_cascade_patient_org() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    old_org uuid;
    new_org uuid;
BEGIN
    SELECT organization_id INTO old_org FROM locations_location WHERE id = OLD.location_id;
    SELECT organization_id INTO new_org FROM locations_location WHERE id = NEW.location_id;
    -- A move between two branches of one hospital changes nothing here (and
    -- must stay cheap: the portal moves whole branches of patients at once).
    IF old_org IS DISTINCT FROM new_org THEN
        PERFORM momcare_cascade_tenant_columns(
            ARRAY(SELECT id FROM patients_pregnancy WHERE patient_id = NEW.id), new_org
        );
    END IF;
    RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION momcare_cascade_pregnancy_org() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    new_org uuid;
BEGIN
    SELECT l.organization_id INTO new_org
      FROM patients_patient p JOIN locations_location l ON l.id = p.location_id
     WHERE p.id = NEW.patient_id;
    PERFORM momcare_cascade_tenant_columns(ARRAY[NEW.id], new_org);
    RETURN NULL;
END
$$;
"""

FORWARD = [
    DERIVE_FROM_ALERT,
    CASCADE,
    "CREATE TRIGGER derive_organization BEFORE INSERT OR UPDATE ON alerts_alert "
    "FOR EACH ROW EXECUTE FUNCTION momcare_derive_org_from_pregnancy();",
    "CREATE TRIGGER derive_organization BEFORE INSERT OR UPDATE ON alerts_alertevent "
    "FOR EACH ROW EXECUTE FUNCTION momcare_derive_org_from_alert();",
    "CREATE TRIGGER cascade_tenant_columns AFTER UPDATE OF location_id ON patients_patient "
    "FOR EACH ROW WHEN (OLD.location_id IS DISTINCT FROM NEW.location_id) "
    "EXECUTE FUNCTION momcare_cascade_patient_org();",
    "CREATE TRIGGER cascade_tenant_columns AFTER UPDATE OF patient_id ON patients_pregnancy "
    "FOR EACH ROW WHEN (OLD.patient_id IS DISTINCT FROM NEW.patient_id) "
    "EXECUTE FUNCTION momcare_cascade_pregnancy_org();",
]

REVERSE = [
    "DROP TRIGGER IF EXISTS cascade_tenant_columns ON patients_pregnancy;",
    "DROP TRIGGER IF EXISTS cascade_tenant_columns ON patients_patient;",
    "DROP TRIGGER IF EXISTS derive_organization ON alerts_alertevent;",
    "DROP TRIGGER IF EXISTS derive_organization ON alerts_alert;",
    "DROP FUNCTION IF EXISTS momcare_cascade_pregnancy_org();",
    "DROP FUNCTION IF EXISTS momcare_cascade_patient_org();",
    "DROP FUNCTION IF EXISTS momcare_cascade_tenant_columns(uuid[], uuid);",
    "DROP FUNCTION IF EXISTS momcare_derive_org_from_alert();",
]


def _field():
    return momcare_platform.core.common.fields.DerivedTenantForeignKey(
        db_constraint=False,
        db_index=False,
        editable=False,
        null=True,
        on_delete=models.DO_NOTHING,
        related_name="+",
        to="organization.organization",
    )


class Migration(migrations.Migration):
    dependencies = [
        ("alerts", "0005_alert_ladder_started_at_alter_alertevent_kind"),
        ("monitoring", "0023_tenant_column_and_trigger"),
        ("patients", "0029_copy_legacy_emergency_contacts"),
    ]

    operations = [
        migrations.AddField(model_name="alert", name="organization", field=_field()),
        migrations.AddField(model_name="alertevent", name="organization", field=_field()),
        migrations.RunSQL(FORWARD, reverse_sql=REVERSE),
    ]
