"""Phase 13, step 2 of 3: backfill the derived ``organization_id``, make it NOT
NULL and index it -- each step written to be safe on a live table.

Non-atomic on purpose: the backfill commits every 5,000 rows (no long-held row
locks), ``VALIDATE CONSTRAINT`` lets reads and writes continue, and the
indexes are built ``CONCURRENTLY`` (which cannot run inside a transaction).
New rows written meanwhile are filled by the trigger from ``0023``.

If a step fails half-way (e.g. a lost connection during ``CREATE INDEX
CONCURRENTLY``, which then leaves an INVALID index), re-running ``migrate``
is safe: the backfill only touches NULL rows, the check is re-created, and
``0024`` is re-applied from the start -- drop an INVALID index by hand first
(``DROP INDEX CONCURRENTLY reading_org_recorded;``), see DEPLOY.md.
"""

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models

import momcare_platform.core.common.fields
from momcare_platform.core.common.online_schema import drop_not_null_check, not_null_steps, touch_in_batches

TABLES = ("monitoring_vitalreading", "monitoring_riskassessment")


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

    dependencies = [("monitoring", "0023_tenant_column_and_trigger")]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
        *[
            migrations.RunSQL(not_null_steps(table, "organization_id"), drop_not_null_check(table, "organization_id"))
            for table in TABLES
        ],
        migrations.AlterField(model_name="vitalreading", name="organization", field=_field()),
        migrations.AlterField(model_name="riskassessment", name="organization", field=_field()),
        *[
            migrations.RunSQL(drop_not_null_check(table, "organization_id"), migrations.RunSQL.noop)
            for table in TABLES
        ],
        AddIndexConcurrently(
            model_name="vitalreading",
            index=models.Index(fields=["organization", "-recorded_at"], name="reading_org_recorded"),
        ),
        AddIndexConcurrently(
            model_name="riskassessment",
            index=models.Index(fields=["organization", "-assessed_at"], name="assessment_org_assessed"),
        ),
    ]
