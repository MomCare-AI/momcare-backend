"""``monitoring_device``'s policy for NGO-owned bands (Phase 10A, decision D18).

Recorded in the Phase 5 design doc and filled in here. A band row is visible to:

- its owning hospital (``organization_id = app.current_org_id``, unchanged);
- the hospital an NGO band is lent to (``loaned_organization_id``);
- the hospital whose pregnancy wears it (the wearer clause: an NGO band lent to
  a mother is paired at *her* hospital, whose readings it then carries);
- its owning NGO (``owner_ngo_id = app.current_ngo_id``).

Every clause is a comparison against a tenant variable, so the policy stays
fail-closed: no variable set, no row. Nothing about readings changes:
``monitoring_vitalreading``, ``monitoring_riskassessment``, alerts and
``monitoring_deviceevent`` keep their hospital-only policies, so an NGO session
reads a band's battery and last sync from this row and never a reading.
"""

from django.db import migrations

ORG = "NULLIF(current_setting('app.current_org_id', true), '')::uuid"
NGO = "NULLIF(current_setting('app.current_ngo_id', true), '')::uuid"
BYPASS = "current_setting('app.rls_bypass', true) = 'on'"

NEW_POLICY = f"""
DROP POLICY IF EXISTS tenant_isolation ON monitoring_device;
CREATE POLICY tenant_isolation ON monitoring_device FOR ALL USING (
    (organization_id = {ORG})
    OR (loaned_organization_id = {ORG})
    OR (owner_ngo_id = {NGO})
    OR (assigned_pregnancy_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM patients_pregnancy pr
        JOIN patients_patient p ON p.id = pr.patient_id
        JOIN locations_location l ON l.id = p.location_id
        WHERE pr.id = monitoring_device.assigned_pregnancy_id
          AND l.organization_id = {ORG}
    ))
    OR {BYPASS}
);
"""

OLD_POLICY = f"""
DROP POLICY IF EXISTS tenant_isolation ON monitoring_device;
CREATE POLICY tenant_isolation ON monitoring_device FOR ALL USING (
    (organization_id = {ORG}) OR {BYPASS}
);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0021_ngo_owned_bands"),
    ]

    operations = [
        migrations.RunSQL(sql=NEW_POLICY, reverse_sql=OLD_POLICY),
    ]
