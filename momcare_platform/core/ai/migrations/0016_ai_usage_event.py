"""``AIUsageEvent`` (Phase 16, design A3/X11) and its RLS.

A hospital session sees its own hospital's rows; rows with no hospital (a
platform-side call, e.g. the summary-template review) only through the bypass,
which is also how the writer (``core/ai/usage.py``) and the Phase 23 console
read. Fail-closed like every tenant table; settings read through scalar
subqueries (Phase 13). The table holds no prompt and no answer.
"""

import django.db.models.deletion
import uuid
from django.db import migrations, models


_TABLE = "ai_aiusageevent"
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
        ("ai", "0015_replace_retired_default_model"),
        (
            "organization",
            "0043_feature_switches",
        ),
    ]

    operations = [
        migrations.CreateModel(
            name="AIUsageEvent",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "feature",
                    models.CharField(
                        choices=[
                            ("summary", "Patient summary"),
                            ("reading_advice", "Reading advice"),
                            ("note_enhance", "Note wording"),
                            ("care_plan", "Weekly care plan"),
                            ("care_plan_research", "Weekly care plan (web search)"),
                            ("population_insight", "Population insight"),
                            ("meal_photo", "Meal photo recognition"),
                            ("template_enhance", "Summary template review"),
                            ("unattributed", "Unattributed"),
                        ],
                        db_index=True,
                        max_length=30,
                    ),
                ),
                ("model", models.CharField(max_length=200)),
                ("ok", models.BooleanField()),
                (
                    "status_code",
                    models.PositiveSmallIntegerField(blank=True, null=True),
                ),
                ("prompt_tokens", models.PositiveIntegerField(blank=True, null=True)),
                (
                    "completion_tokens",
                    models.PositiveIntegerField(blank=True, null=True),
                ),
                ("total_tokens", models.PositiveIntegerField(blank=True, null=True)),
                (
                    "cost",
                    models.DecimalField(blank=True, decimal_places=8, max_digits=12, null=True),
                ),
                ("latency_ms", models.PositiveIntegerField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                (
                    "organization",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="organization.organization",
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at"],
                "indexes": [
                    models.Index(
                        fields=["organization", "created_at"],
                        name="ai_aiusagee_organiz_46f169_idx",
                    )
                ],
            },
        ),
        migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE),
    ]
