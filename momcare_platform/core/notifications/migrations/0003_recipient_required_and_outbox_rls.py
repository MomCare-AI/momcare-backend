"""Every notification now has a recipient (0002 gave the old ones theirs),
and the email outbox gets the same fail-closed RLS as every tenant table
(see organization/0006 for why NULLIF / SET LOCAL / FORCE are each needed).

``organization_notification`` keeps the policy 0022 gave it: still scoped on
its own ``organization_id``; a row with no hospital (her own, before
enrolment) matches no hospital session. ``notifications_notificationpreference``
has no policy on purpose: it is about one person, holds nothing clinical, and
only its own user reads or writes it.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

_TABLES = ("notifications_emailoutbox",)

_USING = "organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid"

_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"


def _enable_sql() -> str:
    condition = f"({_USING}) OR {_BYPASS}"
    statements = []
    for table in _TABLES:
        statements += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY tenant_isolation ON {table} FOR ALL USING ({condition});",
        ]
    return "\n".join(statements)


def _disable_sql() -> str:
    statements = []
    for table in _TABLES:
        statements += [
            f"DROP POLICY IF EXISTS tenant_isolation ON {table};",
            f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
        ]
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0002_give_existing_notifications_recipients"),
    ]

    operations = [
        migrations.AlterField(
            model_name="notification",
            name="recipient",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="notifications",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
