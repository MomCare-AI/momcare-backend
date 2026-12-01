"""Row-Level Security for the Phase 5 device-event table.

Same fail-closed design and bypass path as 0006/0022/0035; see 0006's
docstring for why NULLIF / SET LOCAL / FORCE are each necessary. The table
carries the band owner's ``organization_id`` directly, so the policy needs no
join.

``monitoring_devicemodel`` (the same phase) deliberately has no policy: the
band catalogue is platform reference data, the same for every hospital, like
the geo tables. ``monitoring_device`` and ``monitoring_vitalreading`` keep the
policies 0006 gave them; their new columns change nothing about who owns a row.
"""

from django.db import migrations

_TABLES = ("monitoring_deviceevent",)

_USING = "organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid"

_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"


def _enable_sql() -> str:
    condition = f"({_USING}) OR {_BYPASS}"
    statements = []
    for table in _TABLES:
        statements.extend(
            [
                f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
                f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
                f"CREATE POLICY tenant_isolation ON {table} FOR ALL USING ({condition});",
            ],
        )
    return "\n".join(statements)


def _disable_sql() -> str:
    statements = []
    for table in _TABLES:
        statements.extend(
            [
                f"DROP POLICY IF EXISTS tenant_isolation ON {table};",
                f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
                f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
            ],
        )
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [
        ("organization", "0037_phase5_device_ingestion"),
        ("monitoring", "0019_phase5_device_ingestion"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
