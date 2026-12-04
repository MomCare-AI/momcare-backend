"""Load the first sourced weekly content (``guidance/weekly_seed.py``).

Only inserts weeks that have no entry yet, so re-running (or an entry edited in
Django admin) changes nothing; reversing removes exactly these.
"""

from django.db import migrations


def load(apps, schema_editor):
    from momcare_platform.modules.pregnancy.guidance.weekly_seed import WEEKS  # noqa: PLC0415

    Weekly = apps.get_model("guidance", "WeeklyContent")
    for stage, week, title_en, body_en, title_ur, body_ur, (source_name, source_url) in WEEKS:
        if Weekly.objects.filter(stage=stage, week=week).exists():
            continue
        Weekly.objects.create(
            stage=stage,
            week=week,
            title_en=title_en,
            body_en=body_en,
            title_ur=title_ur,
            body_ur=body_ur,
            source_name=source_name,
            source_url=source_url,
        )


def unload(apps, schema_editor):
    from momcare_platform.modules.pregnancy.guidance.weekly_seed import WEEKS  # noqa: PLC0415

    Weekly = apps.get_model("guidance", "WeeklyContent")
    for stage, week, title_en, *_rest in WEEKS:
        Weekly.objects.filter(stage=stage, week=week, title_en=title_en).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("guidance", "0004_weeklycontent"),
    ]

    operations = [migrations.RunPython(load, unload)]
