"""Every ISO 3166-1 country and its ISO 3166-2 subdivisions, plus a few real
Pakistan districts for the district picker (see ``loaders.PAKISTAN_DISTRICTS``).

Reference data from ``pycountry``; GeoNames districts are added later by
``manage.py load_admin_areas`` (the download was not reachable at build time).
"""

from django.db import migrations


def seed(apps, schema_editor):
    from momcare_platform.core.geo import loaders  # noqa: PLC0415

    Country = apps.get_model("geo", "Country")
    AdminArea = apps.get_model("geo", "AdminArea")
    loaders.load_countries(Country)
    loaders.load_iso_subdivisions(Country, AdminArea)
    loaders.seed_pakistan_districts(AdminArea)


class Migration(migrations.Migration):
    dependencies = [("geo", "0001_initial")]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
