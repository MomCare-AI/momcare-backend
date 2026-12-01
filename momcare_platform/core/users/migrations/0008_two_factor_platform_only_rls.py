"""Platform-only RLS for the two-factor tables (Phase 9).

A TOTP secret and the recovery-code hashes belong to platform-admin accounts
only, and every read goes through ``core/users/mfa.py`` under ``bypass_rls()``.
The policy has no tenant clause, so a hospital session -- whatever a future
bug asks for -- reads zero rows.
"""

from django.db import migrations

_TABLES = ["users_totpdevice", "users_mfarecoverycode"]

_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"


def _enable_sql() -> str:
    statements = []
    for table in _TABLES:
        statements += [
            f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
            f"CREATE POLICY platform_only ON {table} FOR ALL USING ({_BYPASS});",
        ]
    return "\n".join(statements)


def _disable_sql() -> str:
    statements = []
    for table in _TABLES:
        statements += [
            f"DROP POLICY IF EXISTS platform_only ON {table};",
            f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
            f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
        ]
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [
        ("users", "0007_two_factor_and_session_mfa"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
