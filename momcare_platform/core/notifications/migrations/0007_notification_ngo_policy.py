"""NGO members get notifications (Phase 10B).

``organization_notification`` was scoped on ``organization_id`` alone, so a row
for an NGO member (no hospital) was invisible to every tenant session. The
policy now also admits ``ngo_id = app.current_ngo_id`` -- the same fail-closed
NULLIF form on the NGO's own variable, so a hospital session still never sees
an NGO member's row and an NGO session never sees a hospital's.
"""

from django.db import migrations

_TABLE = "organization_notification"
ORG = "NULLIF(current_setting('app.current_org_id', true), '')::uuid"
NGO = "NULLIF(current_setting('app.current_ngo_id', true), '')::uuid"
BYPASS = "current_setting('app.rls_bypass', true) = 'on'"

_NEW = f"(organization_id = {ORG}) OR (ngo_id = {NGO}) OR {BYPASS}"
_OLD = f"(organization_id = {ORG}) OR {BYPASS}"


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0006_notification_ngo_and_more"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"DROP POLICY IF EXISTS tenant_isolation ON {_TABLE};",
                f"CREATE POLICY tenant_isolation ON {_TABLE} FOR ALL USING ({_NEW});",
            ],
            reverse_sql=[
                f"DROP POLICY IF EXISTS tenant_isolation ON {_TABLE};",
                f"CREATE POLICY tenant_isolation ON {_TABLE} FOR ALL USING ({_OLD});",
            ],
        ),
    ]
