"""EXPLAIN ANALYZE the hottest queries as a role that cannot bypass RLS (Phase 13).

    uv run python manage.py seed_loadtest --hospitals 2 --patients 250 --staff 25 --history-days 7
    uv run python scripts/explain_hot_queries.py [--org-name "Load Hospital 1"] [--runs 5] [--plans DIR]

Runs every query twice, each time inside a transaction that is rolled back:

- **before**: the Phase 13 indexes dropped and the four hot tables' RLS policies
  put back to the pre-Phase-13 joins (pregnancy -> patient -> location);
- **after**: the schema as migrated (direct ``organization_id`` policies, the
  ``(organization_id, time)`` indexes).

The session is a temporary NOBYPASSRLS role with ``app.current_org_id`` set, as
in production -- RLS cost only shows up for such a role. Prints a Markdown table
(median execution ms of ``--runs`` runs, buffers hit, the scan types used) for
the design doc, and with ``--plans`` writes every plan as text.

Never run against production: it creates a role and drops indexes (inside a
rolled-back transaction, but still under an ACCESS EXCLUSIVE lock).
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import uuid
from datetime import timedelta
from pathlib import Path

import django

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.local")
django.setup()

from django.db import connection, transaction  # noqa: E402
from django.db.models import Avg, Count, Max, Q  # noqa: E402
from django.utils import timezone  # noqa: E402

from momcare_platform.core.common.rls import bypass_rls  # noqa: E402
from momcare_platform.core.notifications.models import Notification  # noqa: E402
from momcare_platform.core.organization.models import AuditLog, Organization  # noqa: E402
from momcare_platform.core.patients.models import Patient, Pregnancy  # noqa: E402
from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent  # noqa: E402
from momcare_platform.modules.pregnancy.care_plans.models import CarePlan  # noqa: E402
from momcare_platform.modules.pregnancy.vitals.models import Device, RiskAssessment, VitalReading  # noqa: E402

PHASE13_INDEXES = (
    "reading_org_recorded",
    "assessment_org_assessed",
    "alert_org_status_raised",
    "alertevent_org_created",
)
JOIN_POLICY = """EXISTS (SELECT 1 FROM patients_pregnancy pr JOIN patients_patient p ON p.id = pr.patient_id
    JOIN locations_location l ON l.id = p.location_id WHERE pr.id = {table}.pregnancy_id
    AND l.organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    OR current_setting('app.rls_bypass', true) = 'on'"""
EVENT_JOIN_POLICY = """EXISTS (SELECT 1 FROM alerts_alert a JOIN patients_pregnancy pr ON pr.id = a.pregnancy_id
    JOIN patients_patient p ON p.id = pr.patient_id JOIN locations_location l ON l.id = p.location_id
    WHERE a.id = alerts_alertevent.alert_id
    AND l.organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    OR current_setting('app.rls_bypass', true) = 'on'"""


def queries(org, pregnancy, alert, device, staff_user, mother_user):
    """(name, queryset or callable returning (sql, params)) -- the shapes the
    list endpoints, dashboard KPIs, worklist, readings and reports run."""
    now = timezone.now()
    week = now - timedelta(days=7)
    month = now - timedelta(days=30)
    by_org = {"pregnancy__patient__location__organization": org}
    live = (Alert.STATUS_OPEN, Alert.STATUS_ACKNOWLEDGED)
    return [
        (
            "patients list (page 1)",
            Patient.objects.filter(location__organization=org, is_active=True).order_by("last_name", "first_name")[
                :25
            ],
        ),
        (
            "patient search (trigram)",
            Patient.objects.filter(location__organization=org, last_name__icontains="Mother 12")[:25],
        ),
        (
            "pregnancy readings (page 1)",
            VitalReading.objects.filter(pregnancy=pregnancy).order_by("-recorded_at")[:25],
        ),
        (
            "her readings (patient app)",
            VitalReading.objects.filter(pregnancy__patient__user=mother_user).order_by("-recorded_at")[:25],
        ),
        (
            "current risk (latest by reading time)",
            RiskAssessment.objects.filter(pregnancy=pregnancy).order_by("-reading__recorded_at")[:1],
        ),
        (
            "vitals summary (7 days)",
            VitalReading.objects.filter(pregnancy=pregnancy, recorded_at__gte=week)
            .values("pregnancy")
            .annotate(a=Avg("systolic_bp"), m=Max("heart_rate")),
        ),
        (
            "alerts list (live, page 1)",
            Alert.objects.filter(**by_org, status__in=live)
            .select_related("pregnancy__patient")
            .order_by("-raised_at")[:25],
        ),
        ("alerts list via RLS only", Alert.objects.filter(status__in=live).order_by("-raised_at")[:25]),
        ("alert events (detail)", AlertEvent.objects.filter(alert=alert).order_by("created_at")),
        (
            "risk review queue count (KPI)",
            RiskAssessment.objects.filter(**by_org, review_status="pending", level_changed=True)
            .filter(Q(final_risk_level__in=("medium", "high")) | Q(flagged_for_review=True))
            .values("pregnancy")
            .distinct(),
        ),
        (
            "unseen readings (worklist)",
            Patient.objects.filter(location__organization=org, last_risk_change_at__gte=week).order_by(
                "-last_risk_change_at"
            )[:25],
        ),
        (
            "quick lookup KPIs (pregnancies by status)",
            Pregnancy.objects.filter(patient__location__organization=org).values("status").annotate(n=Count("id")),
        ),
        (
            "report: readings in 30 days (hospital)",
            VitalReading.objects.filter(**by_org, recorded_at__gte=month).values("source").annotate(n=Count("id")),
        ),
        (
            "report: assessments by level (hospital)",
            RiskAssessment.objects.filter(**by_org, assessed_at__gte=month)
            .values("final_risk_level")
            .annotate(n=Count("id")),
        ),
        (
            "report: readings in 30 days (direct column)",
            VitalReading.objects.filter(organization=org, recorded_at__gte=month)
            .values("source")
            .annotate(n=Count("id")),
        ),
        (
            "report: assessments by level (direct column)",
            RiskAssessment.objects.filter(organization=org, assessed_at__gte=month)
            .values("final_risk_level")
            .annotate(n=Count("id")),
        ),
        (
            "report: alerts by level (hospital)",
            Alert.objects.filter(**by_org, raised_at__gte=month).values("level").annotate(n=Count("id")),
        ),
        (
            "report: escalation events (hospital)",
            AlertEvent.objects.filter(alert__pregnancy__patient__location__organization=org, created_at__gte=month)
            .values("kind")
            .annotate(n=Count("id")),
        ),
        ("device list (hospital)", Device.objects.filter(organization=org).order_by("serial_number")[:25]),
        ("window idempotency probe", VitalReading.objects.filter(device=device, window_start=now)),
        (
            "notification unread count",
            Notification.objects.filter(recipient=staff_user, is_read=False)
            .values("recipient")
            .annotate(n=Count("id")),
        ),
        ("care plan (current)", CarePlan.objects.filter(pregnancy=pregnancy).order_by("-period_start")[:1]),
        ("audit log (hospital, page 1)", AuditLog.objects.filter(user__organization=org).order_by("-timestamp")[:25]),
    ]


def _walk(node, found):
    found.add(f"{node['Node Type']}{' on ' + node['Relation Name'] if 'Relation Name' in node else ''}")
    for child in node.get("Plans", []):
        _walk(child, found)


def _explain(cursor, queryset, runs):
    sql, params = queryset.query.sql_with_params()
    times, plan = [], None
    for _ in range(runs):
        cursor.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params)
        raw = cursor.fetchone()[0]
        plan = (json.loads(raw) if isinstance(raw, str) else raw)[0]
        times.append(plan["Execution Time"])
    cursor.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql, params)
    text = "\n".join(row[0] for row in cursor.fetchall())
    nodes: set[str] = set()
    _walk(plan["Plan"], nodes)
    seq = sorted(n.split(" on ")[1] for n in nodes if n.startswith("Seq Scan on"))
    return statistics.median(times), plan["Plan"].get("Shared Hit Blocks", 0), seq, text


def run(mode, role, org, args, items):
    results = {}
    with transaction.atomic(), connection.cursor() as cursor:
        if mode == "before":
            for index in PHASE13_INDEXES:
                cursor.execute(f"DROP INDEX IF EXISTS {index}")
            for table in ("monitoring_vitalreading", "monitoring_riskassessment", "alerts_alert"):
                cursor.execute(f"DROP POLICY tenant_isolation ON {table}")
                cursor.execute(f"CREATE POLICY tenant_isolation ON {table} USING ({JOIN_POLICY.format(table=table)})")
            cursor.execute("DROP POLICY tenant_isolation ON alerts_alertevent")
            cursor.execute(f"CREATE POLICY tenant_isolation ON alerts_alertevent USING ({EVENT_JOIN_POLICY})")
        cursor.execute("ANALYZE")
        cursor.execute(f'SET LOCAL ROLE "{role}"')
        cursor.execute("SELECT set_config('app.rls_bypass', '', true)")
        cursor.execute("SELECT set_config('app.current_org_id', %s, true)", [str(org.pk)])
        for name, queryset in items:
            results[name] = _explain(cursor, queryset, args.runs)
        transaction.set_rollback(True)
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--org-name", default="Load Hospital 1")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--plans", default="")
    args = parser.parse_args()
    with bypass_rls():
        org = Organization.objects.get(name=args.org_name)
        pregnancy = (
            Pregnancy.objects.filter(patient__location__organization=org)
            .annotate(n=Count("readings"))
            .order_by("-n")
            .first()
        )
        alert = Alert.objects.filter(pregnancy__patient__location__organization=org).first()
        device = Device.objects.filter(organization=org).first()
        staff_user = org.owner
        mother_user = pregnancy.patient.user
        counts = {
            "readings": VitalReading.objects.count(),
            "assessments": RiskAssessment.objects.count(),
            "alerts": Alert.objects.count(),
            "patients": Patient.objects.count(),
        }
    role = f"explain_probe_{uuid.uuid4().hex[:8]}"
    with connection.cursor() as cursor:
        cursor.execute(f'CREATE ROLE "{role}" NOLOGIN NOBYPASSRLS')
        cursor.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
        cursor.execute(f'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{role}"')
    try:
        items = queries(org, pregnancy, alert, device, staff_user, mother_user)
        before = run("before", role, org, args, items)
        after = run("after", role, org, args, items)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f'DROP OWNED BY "{role}"')
            cursor.execute(f'DROP ROLE "{role}"')
    print(f"Data: {counts}; hospital {args.org_name}; median of {args.runs} runs; NOBYPASSRLS role\n")
    print("| # | Query | before ms | after ms | seq scans after |")
    print("|---|---|---|---|---|")
    for number, (name, _queryset) in enumerate(items, 1):
        b, a = before[name], after[name]
        print(f"| {number} | {name} | {b[0]:.2f} | {a[0]:.2f} | {', '.join(a[2]) or '-'} |")
    if args.plans:
        out = Path(args.plans)
        out.mkdir(parents=True, exist_ok=True)
        for number, (name, _queryset) in enumerate(items, 1):
            (out / f"{number:02d}-before.txt").write_text(f"{name}\n\n{before[name][3]}\n")
            (out / f"{number:02d}-after.txt").write_text(f"{name}\n\n{after[name][3]}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
