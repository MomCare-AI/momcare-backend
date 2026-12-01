"""Move the stored AI model off ``google/gemini-2.0-flash-001``.

OpenRouter stopped serving that id, so every AI call made with it failed.
Only that exact retired id is replaced (with ``google/gemini-2.5-flash``, the
new default). Any other model a platform admin picked on purpose is left
alone.
"""

from django.db import migrations, models

RETIRED_MODEL = "google/gemini-2.0-flash-001"
REPLACEMENT_MODEL = "google/gemini-2.5-flash"


def replace_retired_model(apps, schema_editor):
    AIProviderConfig = apps.get_model("ai", "AIProviderConfig")
    AIProviderConfig.objects.filter(current_model=RETIRED_MODEL).update(current_model=REPLACEMENT_MODEL)


class Migration(migrations.Migration):
    dependencies = [
        ("ai", "0014_seed_default_summary_template"),
    ]

    operations = [
        migrations.AlterField(
            model_name="aiproviderconfig",
            name="current_model",
            field=models.CharField(
                help_text="An OpenRouter model id, e.g. 'google/gemini-2.5-flash'.",
                max_length=200,
            ),
        ),
        # Not reversible on purpose: putting back a model OpenRouter no longer
        # serves would only break AI again.
        migrations.RunPython(replace_retired_model, migrations.RunPython.noop),
    ]
