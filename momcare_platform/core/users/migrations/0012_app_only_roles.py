"""Seed the two app-only roles (Phase 16, design X4).

``ngo_field_worker`` (an NGO's LHW/CHW or ambulance crew; ``User.ngo``) and
``family_member`` (no tenant). Seeded now so ``get_portal`` can map every role
explicitly and fail closed on anything else; no feature uses them yet (Phase
21: field work, Phase 19: family access). Neither is in ``NGO_ROLE_CODES``, so
no existing permission class admits them.
"""

from django.db import migrations

ROLES = [
    (
        "ngo_field_worker",
        "NGO Field Worker",
        "An NGO's community health worker or ambulance crew member; uses the field app only.",
    ),
    (
        "family_member",
        "Family Member",
        "A relative she invited to follow her pregnancy, read-only and by consent; uses the app only.",
    ),
]


def seed_roles(apps, schema_editor):
    Role = apps.get_model("users", "Role")
    for code, name, description in ROLES:
        Role.objects.get_or_create(code=code, defaults={"name": name, "description": description})


def unseed_roles(apps, schema_editor):
    Role = apps.get_model("users", "Role")
    Role.objects.filter(code__in=[code for code, _n, _d in ROLES]).delete()


class Migration(migrations.Migration):
    dependencies = [("users", "0011_auth_event")]

    operations = [migrations.RunPython(seed_roles, unseed_roles)]
