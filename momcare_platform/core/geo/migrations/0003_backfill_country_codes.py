"""Turn every existing free-text ``country`` into an ISO code (decision D23).

Matching is exact (case and surrounding spaces forgiven, plus the few short
names the onboarding form uses): a near-miss is reported, never guessed, because
the code decides which population the risk model judges a hospital's patients
as. Anything unmatched is printed here and keeps its text with an empty code;
``manage.py load_admin_areas --report-unmatched`` lists it again later.
"""

from django.db import migrations

_MODELS = [
    ("organization", "Organization"),
    ("locations", "Location"),
    ("patients", "Patient"),
    ("users", "User"),
]


def backfill(apps, schema_editor):
    from momcare_platform.core.geo import loaders  # noqa: PLC0415

    # Every hospital's rows, whatever role runs migrations: this is a schema
    # change, not a request, and RLS would otherwise hide all but none of them.
    schema_editor.execute("SET LOCAL app.rls_bypass = 'on'")
    unmatched = loaders.backfill_country_codes([apps.get_model(app, name) for app, name in _MODELS])
    for label, texts in unmatched.items():
        print(f"\n  [geo] {label}: no ISO country for {sorted(texts)!r} - left as text, code empty")


class Migration(migrations.Migration):
    dependencies = [
        ("geo", "0002_seed_iso"),
        ("organization", "0034_organization_admin1_organization_admin2_and_more"),
        ("locations", "0005_location_admin1_location_admin2_and_more"),
        ("patients", "0023_patient_admin1_patient_admin2_patient_country_code_and_more"),
        ("users", "0005_user_admin1_user_admin2_user_country_code_and_more"),
    ]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
