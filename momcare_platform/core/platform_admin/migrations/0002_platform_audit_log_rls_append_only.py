"""Platform-only RLS and an append-only guard for PlatformAuditLog (Phase 9).

The policy has **no tenant clause**: only a ``bypass_rls()`` path (the
platform-admin console, Django admin, management commands) can read or write a
row. A hospital session sees nothing, not even rows naming its own hospital --
this is the platform team's record, not the hospital's.

The UPDATE/DELETE trigger reuses ``momcare_refuse_change()`` from
organization 0042.
"""

from django.db import migrations

_TABLE = "platform_admin_platformauditlog"

_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"


def _enable_sql() -> str:
    return "\n".join(
        [
            f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY platform_only ON {_TABLE} FOR ALL USING ({_BYPASS});",
            f"CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON {_TABLE} "
            "FOR EACH ROW EXECUTE FUNCTION momcare_refuse_change();",
        ],
    )


def _disable_sql() -> str:
    return "\n".join(
        [
            f"DROP TRIGGER IF EXISTS append_only ON {_TABLE};",
            f"DROP POLICY IF EXISTS platform_only ON {_TABLE};",
            f"ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY;",
            f"ALTER TABLE {_TABLE} DISABLE ROW LEVEL SECURITY;",
        ],
    )


class Migration(migrations.Migration):
    dependencies = [
        ("platform_admin", "0001_initial"),
        ("organization", "0042_organization_decision_rls_append_only"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
