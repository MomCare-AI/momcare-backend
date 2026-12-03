"""Feature switches per hospital on ``ModuleRegistry`` (Phase 16, design X6).

1. The last change's reason, who made it and when (shown to the hospital).
2. The table's missing RLS policy (master design section 1.2, gap 3): a
   hospital session reads only its own switch rows; the console and the
   feature cache read through the bypass with an explicit hospital filter.
   Settings read through scalar subqueries (Phase 13).

No data migration: the semantics turn round in code (no row = on), and no row
existed -- nothing used the table before this phase.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


_TABLE = "organization_moduleregistry"
_ORG = "(SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"

ENABLE = f"""
ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {_TABLE} FOR ALL USING ((organization_id = {_ORG}) OR {_BYPASS});
"""

DISABLE = f"""
DROP POLICY IF EXISTS tenant_isolation ON {_TABLE};
ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} DISABLE ROW LEVEL SECURITY;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("organization", "0042_organization_decision_rls_append_only"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="moduleregistry",
            name="changed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="moduleregistry",
            name="changed_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="moduleregistry",
            name="reason",
            field=models.CharField(blank=True, max_length=500),
        ),
        migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE),
    ]
