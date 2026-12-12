"""Report exports: CSV or PDF, built off the request path (Phase 12).

``request_export`` records the ask and hands it to ``enqueue()`` (queue
``default``; inline when there is no broker). ``run_export`` builds the file
and never raises: a failure is a ``failed`` export with a reason the client can
show. The file is stored privately through the media module
(``MediaAsset(category=report_export)``), leaves only through a 5-minute
signed link, and expires after ``MOMCARE_REPORT_EXPORT_HOURS``:
``cleanup_media`` removes the bytes like any expired upload.
"""

from __future__ import annotations

import csv
import io
import logging
import zoneinfo
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common import retention
from momcare_platform.core.common.csvsafe import safe_cell  # Phase 23: moved to core, one rule
from momcare_platform.core.common.pdf import render_pdf  # Phase 16: moved to core (Unicode font)
from momcare_platform.core.common.permissions import user_role_code
from momcare_platform.core.common.tasks import enqueue
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.services import store_generated
from momcare_platform.modules.pregnancy.reports import alert_response, anc, compliance, executive, patient_list
from momcare_platform.modules.pregnancy.reports.models import ReportExport
from momcare_platform.modules.pregnancy.reports.scope import ReportScope, managed_location_ids, resolve_period

logger = logging.getLogger(__name__)

MIME = {ReportExport.FORMAT_CSV: "text/csv", ReportExport.FORMAT_PDF: "application/pdf"}
TITLES = {
    ReportExport.REPORT_EXECUTIVE: "Executive report",
    ReportExport.REPORT_ANC_INDICATORS: "WHO ANC indicators",
    ReportExport.REPORT_PATIENT_LIST: "Patient list",
    ReportExport.REPORT_ALERT_RESPONSE: "Alert response times",
    ReportExport.REPORT_AUDIT_LOG: "Access audit log",
    ReportExport.REPORT_CONSENT_REPORT: "Consent report",
}
# ── Turning a report into rows ────────────────────────────────────────────────


def flatten(report: dict, sections: list[str]) -> list[tuple[str, str, str]]:
    """(section, metric, value) rows; lists of records get their name or index."""
    rows: list[tuple[str, str, str]] = []

    def walk(section: str, prefix: str, value) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                walk(section, f"{prefix}{key}.", inner)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                label = (item.get("month") or item.get("name") or str(index)) if isinstance(item, dict) else str(index)
                walk(section, f"{prefix}{label}.", item)
        else:
            rows.append((section, prefix.rstrip("."), "" if value is None else str(value)))

    for section in sections:
        walk(section, "", report[section])
    return rows


EXECUTIVE_SECTIONS = [
    "risk",
    "enrolment",
    "alerts",
    "staff_workload",
    "device_coverage",
    "lab_reviews",
    "appointments",
]
ALERT_RESPONSE_HEADER = [
    "Group",
    "Alerts",
    "Acknowledged",
    "Median minutes to acknowledge",
    "P90 minutes to acknowledge",
    "Resolved by a clinician",
    "Median minutes to resolve",
    "P90 minutes to resolve",
    "Resolved by recovery",
    "Resolved without acknowledgement",
    "Still open",
    "Highest tier",
    "Reached tier 3",
]


def alert_response_rows(report: dict) -> list[list[str]]:
    def cells(label: str, row: dict) -> list[str]:
        values = [
            row["alerts"],
            row["acknowledged"],
            row["time_to_acknowledge"]["median_minutes"],
            row["time_to_acknowledge"]["p90_minutes"],
            row["resolved_by_clinician"],
            row["time_to_resolve"]["median_minutes"],
            row["time_to_resolve"]["p90_minutes"],
            row["resolved_by_recovery"],
            row["resolved_without_acknowledgement"],
            row["still_open"],
            row["highest_tier"],
            row["reached_tier_3"],
        ]
        return [label, *("" if v is None else str(v) for v in values)]

    return [cells(group["label"], group) for group in report["groups"]] + [cells("All alerts", report["totals"])]


ANC_HEADER = ["Indicator", "Computable", "Numerator", "Denominator", "Percent", "Definition or reason", "Sources"]


def anc_rows(report: dict) -> list[list[str]]:
    rows = [
        [
            item["name"],
            "yes",
            str(item["numerator"]),
            str(item["denominator"]),
            "" if item["percent"] is None else str(item["percent"]),
            item["definition"],
            ", ".join(item["sources"]),
        ]
        for item in report["indicators"]
    ]
    rows += [
        [item["name"], "no", "", "", "", item["reason"], ", ".join(item["sources"])]
        for item in report["not_computable"]
    ]
    return rows


def build_tables(export: ReportExport) -> tuple[list[str], list[tuple[list[str], list[list[str]]]]]:
    """The export's content as (description lines, [(header, rows)])."""
    scope = ReportScope.from_json(export.organization_id, export.location_ids)
    tz = zoneinfo.ZoneInfo(export.timezone)
    scope_line = "Scope: whole hospital" if scope.location_ids is None else "Scope: selected locations"
    if export.report == ReportExport.REPORT_PATIENT_LIST:
        rows = patient_list.patient_rows(scope, today=timezone.localtime(timezone.now(), tz).date())
        return [scope_line, f"Patients: {len(rows)}"], [(patient_list.HEADER, rows)]
    if export.report == ReportExport.REPORT_CONSENT_REPORT:  # Phase 23: the current answers, no period
        lines, tables = compliance.consent_tables(scope)
        return [scope_line, *lines], tables
    period = resolve_period(export.filters.get("from"), export.filters.get("to"), tz=tz)
    lines = [f"Period: {period.start} to {period.end} ({export.timezone})", scope_line]
    if export.report == ReportExport.REPORT_AUDIT_LOG:  # Phase 23
        rows, truncated = compliance.audit_rows(scope, period)
        note = f" (cut at {compliance.MAX_AUDIT_ROWS}: ask for a shorter period)" if truncated else ""
        return [*lines, f"Rows: {len(rows)}{note}"], [(compliance.AUDIT_HEADER, rows)]
    if export.report == ReportExport.REPORT_ALERT_RESPONSE:
        group_by = alert_response.resolve_group_by(export.filters.get("group_by"))
        report = alert_response.build_alert_response(scope, period, group_by)
        return lines + [f"Grouped by: {group_by}", *report["notes"]], [
            (ALERT_RESPONSE_HEADER, alert_response_rows(report))
        ]
    if export.report == ReportExport.REPORT_EXECUTIVE:
        report = executive.build_executive(scope, period)
        flat = [list(row) for row in flatten(report, EXECUTIVE_SECTIONS)]
        return lines + report["notes"], [(["Section", "Metric", "Value"], flat)]
    report = anc.build_anc_indicators(scope, period)
    lines.append(f"Cohort: {report['cohort']['pregnancies']} pregnancies. {report['cohort']['definition']}")
    sources = [[code, text] for code, text in report["sources"].items()]
    return lines + report["notes"], [(ANC_HEADER, anc_rows(report)), (["Source", "Reference"], sources)]


# ── Rendering ────────────────────────────────────────────────────────────────


def render_csv(title: str, lines: list[str], tables) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([safe_cell(title)])
    for line in lines:
        writer.writerow([safe_cell(line)])
    for header, rows in tables:
        writer.writerow([])
        writer.writerow([safe_cell(cell) for cell in header])
        for row in rows:
            writer.writerow([safe_cell(cell) for cell in row])
    # A BOM so Excel opens UTF-8 names correctly.
    return ("﻿" + buffer.getvalue()).encode("utf-8")


# ── Lifecycle ────────────────────────────────────────────────────────────────


def request_export(*, user, scope: ReportScope, report: str, fmt: str, filters: dict, tz_name: str) -> ReportExport:
    export = ReportExport.objects.create(
        organization_id=scope.organization_id,
        requested_by=user,
        report=report,
        format=fmt,
        filters=filters,
        location_ids=scope.as_json(),
        timezone=tz_name,
    )
    from momcare_platform.modules.pregnancy.reports.tasks import build_export_task  # noqa: PLC0415

    enqueue(build_export_task, str(export.pk), inline=lambda: run_export(export))
    return export


# Reports that name patients or staff: a hospital administrator's only.
ADMIN_ONLY = frozenset(
    {ReportExport.REPORT_PATIENT_LIST, ReportExport.REPORT_AUDIT_LOG, ReportExport.REPORT_CONSENT_REPORT}
)


def requester_may_read(export: ReportExport, user, *, managed=None) -> bool:
    """Whether ``user`` may still read what ``export`` covers. The role and
    branch checks ran when it was requested; a requester demoted, moved off
    the branches or deactivated since then must not build or download it."""
    if user is None or not user.is_active or user.organization_id != export.organization_id:
        return False
    if user_role_code(user) == settings.ROLE_HOSPITAL_ADMIN:
        return True
    if export.report in ADMIN_ONLY or export.location_ids is None:
        return False
    if managed is None:
        managed = managed_location_ids(user)
    return {str(pk) for pk in export.location_ids} <= {str(pk) for pk in managed}


def run_export(export: ReportExport) -> ReportExport:
    if export.is_finished:
        return export  # a redelivered job changes nothing
    if not requester_may_read(export, export.requested_by):
        export.status = ReportExport.STATUS_FAILED
        export.error = "You no longer have access to this report."
        export.finished_at = timezone.now()
        export.save()
        return export
    export.status = ReportExport.STATUS_RUNNING
    export.started_at = timezone.now()
    export.save(update_fields=["status", "started_at", "updated_at"])
    try:
        # A savepoint: inline, this runs inside the request's transaction, and a
        # database error must fail the export, not the whole request.
        with transaction.atomic():
            title = TITLES[export.report]
            lines, tables = build_tables(export)
            lines = [f"Generated {timezone.now():%Y-%m-%d %H:%M} UTC", *lines]
            if export.format == ReportExport.FORMAT_PDF:
                data = render_pdf(
                    title, lines, tables, landscape_page=export.report == ReportExport.REPORT_PATIENT_LIST
                )
            else:
                data = render_csv(title, lines, tables)
            stamp = timezone.now().strftime("%Y%m%d-%H%M")
            export.asset = store_generated(
                data,
                filename=f"momcare-{export.report.replace('_', '-')}-{stamp}.{export.format}",
                mime_type=MIME[export.format],
                extension=export.format,
                organization=export.organization,
                created_by=export.requested_by,
                category=MediaAsset.CATEGORY_REPORT_EXPORT,
                purpose=MediaAsset.PURPOSE_REPORT_EXPORT,
                expires_at=timezone.now() + timedelta(hours=retention.effective("report_exports")),
            )
            export.row_count = sum(len(rows) for _header, rows in tables)
            export.status = ReportExport.STATUS_READY
    except Exception:
        logger.exception("Report export %s failed", export.pk)
        export.asset = None
        export.status = ReportExport.STATUS_FAILED
        export.error = "The export could not be built. Try again, or a shorter period."
    export.finished_at = timezone.now()
    export.save()
    return export
