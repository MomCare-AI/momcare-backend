"""NGO roles and NGO members under RLS (Phase 10A, decision D14).

1. Seeds the two NGO roles, ``ngo_admin`` and ``ngo_coordinator``.
2. Widens ``users_user``'s policy by one clause: an NGO session sees its own
   NGO's members (``ngo_id = app.current_ngo_id``) -- the identity lookup of an
   NGO user's own request runs under it. The hospital clause is unchanged, and
   neither variable can satisfy the other's clause: a hospital session never
   sees an NGO member, an NGO session never sees a hospital account (a
   mother's included).
"""

from django.db import migrations

ROLES = [
    ("ngo_admin", "NGO Admin", "Runs an NGO's band programme: members, service areas, bands."),
    ("ngo_coordinator", "NGO Coordinator", "An NGO's field coordinator: bands, applications, follow-up tasks."),
]

ORG = "NULLIF(current_setting('app.current_org_id', true), '')::uuid"
NGO = "NULLIF(current_setting('app.current_ngo_id', true), '')::uuid"
BYPASS = "current_setting('app.rls_bypass', true) = 'on'"

NEW_POLICY = f"""
DROP POLICY IF EXISTS tenant_isolation ON users_user;
CREATE POLICY tenant_isolation ON users_user FOR ALL USING (
    (organization_id = {ORG}) OR (ngo_id = {NGO}) OR {BYPASS}
);
"""

OLD_POLICY = f"""
DROP POLICY IF EXISTS tenant_isolation ON users_user;
CREATE POLICY tenant_isolation ON users_user FOR ALL USING (
    (organization_id = {ORG}) OR {BYPASS}
);
"""


def seed_roles(apps, schema_editor):
    Role = apps.get_model("users", "Role")
    for code, name, description in ROLES:
        Role.objects.get_or_create(code=code, defaults={"name": name, "description": description})


def unseed_roles(apps, schema_editor):
    Role = apps.get_model("users", "Role")
    Role.objects.filter(code__in=[code for code, _n, _d in ROLES]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("users", "0009_user_ngo"),
        ("ngo", "0002_row_level_security"),
    ]

    operations = [
        migrations.RunPython(seed_roles, unseed_roles),
        migrations.RunSQL(sql=NEW_POLICY, reverse_sql=OLD_POLICY),
    ]
