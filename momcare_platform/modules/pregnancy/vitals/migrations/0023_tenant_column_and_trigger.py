"""Phase 13, step 1 of 3: a database-derived ``organization_id`` on readings and
risk assessments.

Their RLS policies (``organization.0006``) join pregnancy -> patient ->
location for every row a query touches, and each of those tables runs its own
policy inside the subquery. At band volume (~2.9 M readings and as many
assessments per day per 10,000 patients, Phase 5) that join is paid on every
row of every scan. This migration adds the column and the trigger that fills
it; ``0024`` backfills it in small batches and makes it NOT NULL; ``0025``
switches the policy to the column.

Why a trigger and not ``save()``: bulk_create, ``queryset.update()``, raw SQL
and a stale in-memory instance all bypass or defeat application code. The
trigger runs ``BEFORE INSERT OR UPDATE`` and **always overwrites** the column
with the value derived from the row's own pregnancy, whatever was sent, so it
can never disagree with the chain the old policy followed. It runs as the
caller (SECURITY INVOKER), under the caller's RLS: a session that cannot see
the pregnancy derives NULL, and NULL is refused (NOT NULL after ``0024``;
invisible under the policy before it) -- fail closed, as the old WITH CHECK was.

Safe on a live table: ``ADD COLUMN`` without a default is a catalogue change;
no foreign-key constraint is added (no validation scan, no lookup on the
hottest insert path -- the value is copied from the foreign-keyed
``locations_location.organization_id``).
"""

from django.db import migrations, models

import momcare_platform.core.common.fields

DERIVE_FROM_PREGNANCY = """
CREATE OR REPLACE FUNCTION momcare_derive_org_from_pregnancy() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    SELECT l.organization_id INTO NEW.organization_id
      FROM patients_pregnancy pr
      JOIN patients_patient p ON p.id = pr.patient_id
      JOIN locations_location l ON l.id = p.location_id
     WHERE pr.id = NEW.pregnancy_id;
    RETURN NEW;
END
$$;
"""

TABLES = ("monitoring_vitalreading", "monitoring_riskassessment")


def _forward():
    return [DERIVE_FROM_PREGNANCY] + [
        f"CREATE TRIGGER derive_organization BEFORE INSERT OR UPDATE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION momcare_derive_org_from_pregnancy();"
        for table in TABLES
    ]


def _reverse():
    # The function is shared with alerts_alert (alerts.0006), which is
    # unapplied first on the way back, so it can go here.
    return [f"DROP TRIGGER IF EXISTS derive_organization ON {table};" for table in TABLES] + [
        "DROP FUNCTION IF EXISTS momcare_derive_org_from_pregnancy();"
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
        ("monitoring", "0022_ngo_band_row_level_security"),
        ("organization", "0042_organization_decision_rls_append_only"),
    ]

    operations = [
        migrations.AddField(model_name="vitalreading", name="organization", field=_field()),
        migrations.AddField(model_name="riskassessment", name="organization", field=_field()),
        migrations.RunSQL(_forward(), reverse_sql=_reverse()),
    ]
