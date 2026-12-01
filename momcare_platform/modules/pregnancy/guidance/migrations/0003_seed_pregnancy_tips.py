"""Load the first sourced pregnancy tips (``guidance/tips_seed.py``).

Only inserts tips whose English title is not there yet, so re-running (or an
admin having edited a tip) changes nothing; reversing removes exactly these.
"""

from django.db import migrations


def load(apps, schema_editor):
    from momcare_platform.modules.pregnancy.guidance.tips_seed import TIPS  # noqa: PLC0415

    Tip = apps.get_model("guidance", "PregnancyTip")
    for week_from, week_to, order, title_en, body_en, title_ur, body_ur, (source_name, source_url) in TIPS:
        if Tip.objects.filter(title_en=title_en).exists():
            continue
        Tip.objects.create(
            week_from=week_from,
            week_to=week_to,
            order=order,
            title_en=title_en,
            body_en=body_en,
            title_ur=title_ur,
            body_ur=body_ur,
            source_name=source_name,
            source_url=source_url,
        )


def unload(apps, schema_editor):
    from momcare_platform.modules.pregnancy.guidance.tips_seed import TIPS  # noqa: PLC0415

    apps.get_model("guidance", "PregnancyTip").objects.filter(title_en__in=[t[3] for t in TIPS]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("guidance", "0002_row_level_security"),
    ]

    operations = [migrations.RunPython(load, unload)]
