"""Reports after a transfer (Phase 11) and under a NOBYPASSRLS role.

- The sender counts her once, as transferred out, from its frozen snapshot;
  her live pregnancy, alert and readings are the receiver's figures now.
- Every Phase 12 endpoint answers (no 500, no missing rows) while the
  connection *is* a role row-level security binds, like production's
  ``momcare_app``; and the export/insight tables are fail-closed in Postgres.
"""

from __future__ import annotations

import uuid

import pytest
from django.db import connection

from momcare_platform.modules.pregnancy.emergencies.tests.conftest import count_as, probe_role
from momcare_platform.modules.pregnancy.reports.models import PopulationInsight, ReportExport
from momcare_platform.modules.pregnancy.reports.tests.conftest import get, post

pytestmark = pytest.mark.django_db
EXEC = "/api/reports/executive/"


def test_sender_counts_her_only_as_transferred_out(client, world, completed):
    sender = get(client, EXEC, world.sender_auth).json()
    assert sender["enrolment"]["totals"]["transferred_out"] == 1
    assert sender["risk"]["current"]["total"] == 0
    assert sender["alerts"]["raised"] == 0
    receiver = get(client, EXEC, world.receiver_auth).json()
    assert receiver["enrolment"]["totals"]["transferred_in"] == 1
    assert receiver["risk"]["current"]["total"] == 1
    assert receiver["alerts"]["raised"] == 1
    # The sender's branch filter reads the snapshot's branch.
    branch = world.patient.location_id
    narrowed = get(client, EXEC, world.sender_auth, location=str(branch)).json()
    assert narrowed["enrolment"]["totals"]["transferred_out"] == 1


def _become_app_role(cursor) -> None:
    role = f"rpt_app_{uuid.uuid4().hex[:10]}"
    cursor.execute(f'CREATE ROLE "{role}" NOLOGIN NOBYPASSRLS')
    cursor.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
    cursor.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"')
    cursor.execute(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO "{role}"')
    cursor.execute(f'SET LOCAL ROLE "{role}"')
    cursor.execute("SELECT set_config('app.rls_bypass', '', true)")


def test_endpoints_under_rls(client, world, completed):
    # Signed in before the switch (fixture), then served as the restricted role.
    with connection.cursor() as cursor:
        _become_app_role(cursor)
    sender = get(client, EXEC, world.sender_auth)
    assert sender.status_code == 200, sender.content[:300]
    assert sender.json()["enrolment"]["totals"]["transferred_out"] == 1
    receiver = get(client, EXEC, world.receiver_auth)
    assert receiver.status_code == 200, receiver.content[:300]
    assert receiver.json()["risk"]["current"]["total"] == 1
    assert receiver.json()["alerts"]["raised"] == 1
    anc = get(client, "/api/reports/anc-indicators/", world.receiver_auth)
    assert anc.status_code == 200, anc.content[:300]
    for report in ("executive", "anc_indicators", "patient_list"):
        made = post(client, "/api/reports/exports/", world.receiver_auth, {"report": report, "format": "csv"})
        assert made.status_code == 202, made.content[:300]
        assert made.json()["status"] == "ready", made.json()
        detail = get(client, f"/api/reports/exports/{made.json()['id']}/", world.receiver_auth)
        assert detail.status_code == 200
        assert detail.json()["download"]["url"]
    pdf = post(client, "/api/reports/exports/", world.sender_auth, {"report": "executive", "format": "pdf"})
    assert pdf.json()["status"] == "ready"
    insight = get(client, "/api/reports/population-insight/", world.r_provider_auth)
    assert insight.status_code == 200, insight.content[:300]


def test_tables_are_fail_closed_in_postgres(client, world, completed):
    post(client, "/api/reports/exports/", world.sender_auth, {"report": "executive", "format": "csv"})
    get(client, "/api/reports/population-insight/", world.provider_auth)
    assert ReportExport.objects.count() == 1 and PopulationInsight.objects.count() == 1
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        for table in ("reports_reportexport", "reports_populationinsight"):
            assert count_as(cursor, role, table, org=world.sender.org.pk) == 1
            assert count_as(cursor, role, table, org=world.receiver.org.pk) == 0
            assert count_as(cursor, role, table) == 0
