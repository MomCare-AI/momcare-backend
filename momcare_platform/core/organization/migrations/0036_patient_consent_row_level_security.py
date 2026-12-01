"""Row-Level Security for the Phase 4 consent tables (D22).

Same fail-closed design and bypass path as 0006/0022/0035; see 0006's
docstring for why NULLIF / SET LOCAL / FORCE are each necessary. Both tables
carry ``organization_id`` directly, so the policy needs no join.

A consent she gave in the app before any hospital enrolled her has a NULL
``organization_id``: NULL never equals a uuid, so no hospital session sees it.
Only her own self-service views (``bypass_rls`` + a filter on her own user id)
and ``has_consent()`` read such a row. Onboarding her links the row to her new
record and hospital (``link_user_consents_to_patient``), and from then on the
policy shows it to that hospital.

``users_authsession`` (the same phase) deliberately has no policy: it is keyed
by the user, holds no clinical data, and is read by the refresh call before
anyone's hospital is known. Its endpoints filter on ``user=request.user``.
"""

from django.db import migrations

_TABLES = ("patients_patientconsent", "patients_patientconsentevent")

_USING = "organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid"

_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"


def _enable_sql() -> str:
    condition = f"({_USING}) OR {_BYPASS}"
    statements = []
    for table in _TABLES:
        statements.extend(
            [
                f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
                f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
                f"CREATE POLICY tenant_isolation ON {table} FOR ALL USING ({condition});",
            ],
        )
    return "\n".join(statements)


def _disable_sql() -> str:
    statements = []
    for table in _TABLES:
        statements.extend(
            [
                f"DROP POLICY IF EXISTS tenant_isolation ON {table};",
                f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;",
                f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
            ],
        )
    return "\n".join(statements)


class Migration(migrations.Migration):
    dependencies = [
        ("organization", "0035_data_bound_row_level_security"),
        ("patients", "0026_patient_consent"),
    ]

    operations = [
        migrations.RunSQL(sql=_enable_sql(), reverse_sql=_disable_sql()),
    ]
