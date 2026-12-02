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
from xml.sax.saxutils import escape

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from momcare_platform.core.common.tasks import enqueue
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.services import store_generated
from momcare_platform.modules.pregnancy.reports import anc, executive, patient_list
from momcare_platform.modules.pregnancy.reports.models import ReportExport
from momcare_platform.modules.pregnancy.reports.scope import ReportScope, resolve_period

logger = logging.getLogger(__name__)

MIME = {ReportExport.FORMAT_CSV: "text/csv", ReportExport.FORMAT_PDF: "application/pdf"}
TITLES = {
    ReportExport.REPORT_EXECUTIVE: "Executive report",
    ReportExport.REPORT_ANC_INDICATORS: "WHO ANC indicators",
    ReportExport.REPORT_PATIENT_LIST: "Patient list",
}
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value) -> str:
    """A CSV cell that a spreadsheet will not run as a formula (CSV
    injection): text starting with = + - @ gets a leading apostrophe. A plain
    number (``-3.5``) is left alone."""
    text = "" if value is None else str(value)
    if text.startswith(_FORMULA_PREFIXES):
        try:
            float(text)
        except ValueError:
            return "'" + text
    return text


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
    period = resolve_period(export.filters.get("from"), export.filters.get("to"), tz=tz)
    lines = [f"Period: {period.start} to {period.end} ({export.timezone})", scope_line]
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


def render_pdf(title: str, lines: list[str], tables, *, landscape_page: bool) -> bytes:
    from reportlab.lib import colors  # noqa: PLC0415
    from reportlab.lib.pagesizes import A4, landscape  # noqa: PLC0415
    from reportlab.lib.styles import getSampleStyleSheet  # noqa: PLC0415
    from reportlab.lib.units import mm  # noqa: PLC0415
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle  # noqa: PLC0415

    styles = getSampleStyleSheet()
    cell_style = styles["BodyText"].clone("cell", fontSize=7, leading=8.5)
    head_style = cell_style.clone("head", fontName="Helvetica-Bold")
    buffer = io.BytesIO()
    pagesize = landscape(A4) if landscape_page else A4
    doc = SimpleDocTemplate(
        buffer,
        pagesize=pagesize,
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title=title,
        author="MomCare",
    )
    # Every string is escaped: Paragraph reads markup, and names are user text.
    story = [Paragraph(escape(title), styles["Title"])]
    story += [Paragraph(escape(line), styles["BodyText"]) for line in lines]
    width = pagesize[0] - 24 * mm
    for header, rows in tables:
        story.append(Spacer(1, 4 * mm))
        data = [[Paragraph(escape(str(c)), head_style) for c in header]]
        data += [[Paragraph(escape(str(c)), cell_style) for c in row] for row in rows]
        table = LongTable(data, colWidths=[width / len(header)] * len(header), repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8ecf7")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        story.append(table)
    doc.build(story)
    return buffer.getvalue()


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


def run_export(export: ReportExport) -> ReportExport:
    if export.is_finished:
        return export  # a redelivered job changes nothing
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
                expires_at=timezone.now() + timedelta(hours=settings.MOMCARE_REPORT_EXPORT_HOURS),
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
