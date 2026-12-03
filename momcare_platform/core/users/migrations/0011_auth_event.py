"""``AuthEvent`` (Phase 16, design A6/X11): platform-only RLS and append-only.

Like the two-factor tables (``users.0008``), the policy has no tenant clause:
only the bypass reads or writes it, so a hospital (or NGO) session reads zero
rows -- even rows about its own staff. UPDATE is refused by the shared
``momcare_refuse_change()`` trigger (organization 0042); DELETE stays allowed
for the 90-day prune (``manage.py prune_auth_events``).
"""

import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


_TABLE = "users_authevent"
_BYPASS = "(SELECT current_setting('app.rls_bypass', true)) = 'on'"

ENABLE = f"""
ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;
CREATE POLICY platform_only ON {_TABLE} FOR ALL USING ({_BYPASS});
CREATE TRIGGER append_only BEFORE UPDATE ON {_TABLE} FOR EACH ROW EXECUTE FUNCTION momcare_refuse_change();
"""

DISABLE = f"""
DROP TRIGGER IF EXISTS append_only ON {_TABLE};
DROP POLICY IF EXISTS platform_only ON {_TABLE};
ALTER TABLE {_TABLE} NO FORCE ROW LEVEL SECURITY;
ALTER TABLE {_TABLE} DISABLE ROW LEVEL SECURITY;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("organization", "0042_organization_decision_rls_append_only"),
        ("users", "0010_ngo_roles_and_member_rls"),
    ]

    operations = [
        migrations.CreateModel(
            name="AuthEvent",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("login_succeeded", "Signed in"),
                            ("login_failed", "Sign-in failed"),
                            ("login_locked_out", "Sign-in locked out"),
                            ("mfa_failed", "Two-factor code refused"),
                            ("refresh_replay", "Refresh token replayed"),
                            ("session_revoked", "Session signed out"),
                            ("password_reset_requested", "Password reset requested"),
                            ("password_changed", "Password changed"),
                            ("ip_refused", "Refused by IP rule"),
                        ],
                        db_index=True,
                        max_length=30,
                    ),
                ),
                (
                    "email_hash",
                    models.CharField(blank=True, db_index=True, max_length=64),
                ),
                ("role", models.CharField(blank=True, max_length=50)),
                ("portal", models.CharField(blank=True, max_length=20)),
                ("client_type", models.CharField(blank=True, max_length=10)),
                ("ip_prefix", models.CharField(blank=True, max_length=50)),
                ("reason", models.CharField(blank=True, max_length=40)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                (
                    "user",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at"],
                "indexes": [
                    models.Index(
                        fields=["kind", "created_at"],
                        name="users_authe_kind_1ac305_idx",
                    )
                ],
            },
        ),
        migrations.RunSQL(sql=ENABLE, reverse_sql=DISABLE),
    ]
