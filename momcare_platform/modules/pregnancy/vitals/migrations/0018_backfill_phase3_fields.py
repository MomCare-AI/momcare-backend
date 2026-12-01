"""Backfill the Phase 3 columns on assessments scored before the safety net.

Separate from 0017 because Postgres refuses to build 0017's indexes on a table
with pending trigger events from an UPDATE in the same transaction.
"""

from django.db import migrations, models


def backfill_assessments(apps, schema_editor):
    """Rows scored before Phase 3 came from the model alone: their final level
    was the model's level after the Africa rule, and a row "changed" when its
    level differed from the one before it (``previous_risk_level``)."""
    RiskAssessment = apps.get_model("monitoring", "RiskAssessment")
    RiskAssessment.objects.update(model_level=models.F("final_risk_level"), final_source="model")
    RiskAssessment.objects.filter(previous_risk_level=models.F("final_risk_level")).update(level_changed=False)


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0017_phase3_safety_net")]

    operations = [migrations.RunPython(backfill_assessments, migrations.RunPython.noop)]
