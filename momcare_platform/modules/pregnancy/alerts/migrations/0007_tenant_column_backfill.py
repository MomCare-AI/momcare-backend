"""Phase 13, step 2 of 3 for alerts: backfill, NOT NULL, indexes -- live-safe,
exactly as ``monitoring.0024`` (read it for the reasoning). Alerts first:
an event's column is copied from its alert's."""

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models

import momcare_platform.core.common.fields
from momcare_platform.core.common.online_schema import drop_not_null_check, not_null_steps, touch_in_batches

TABLES = ("alerts_alert", "alerts_alertevent")


def backfill(apps, schema_editor):
    for table in TABLES:
        touch_in_batches(schema_editor.connection, table, "organization_id")


def _field():
    return momcare_platform.core.common.fields.DerivedTenantForeignKey(
        db_constraint=False,
        db_index=False,
        editable=False,
        on_delete=models.DO_NOTHING,
        related_name="+",
        to="organization.organization",
    )


class Migration(migrations.Migration):
    atomic = False

    dependencies = [("alerts", "0006_tenant_column_and_triggers")]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
        *[
            migrations.RunSQL(not_null_steps(table, "organization_id"), drop_not_null_check(table, "organization_id"))
            for table in TABLES
        ],
        migrations.AlterField(model_name="alert", name="organization", field=_field()),
        migrations.AlterField(model_name="alertevent", name="organization", field=_field()),
        *[
            migrations.RunSQL(drop_not_null_check(table, "organization_id"), migrations.RunSQL.noop)
            for table in TABLES
        ],
        AddIndexConcurrently(
            model_name="alert",
            index=models.Index(fields=["organization", "status", "-raised_at"], name="alert_org_status_raised"),
        ),
        AddIndexConcurrently(
            model_name="alertevent",
            index=models.Index(fields=["organization", "created_at"], name="alertevent_org_created"),
        ),
    ]
