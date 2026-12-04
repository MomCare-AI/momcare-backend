"""The hospital's compliance exports (Phase 23, design A8), through the Phase 12
export pipeline (``POST /api/reports/exports/``). Hospital administrators only,
like the patient list: both name people.

- ``audit_log`` -- the hospital's access log (``AuditLog``: who read or changed
  which record, from which endpoint, when) for a period of at most 366 days,
  newest first, at most ``MAX_AUDIT_ROWS`` rows (the file says when it was
  cut). CSV only: a log is for a spreadsheet or an auditor's tool, and a PDF of
  50,000 rows helps nobody. A row belongs to the hospital through its user's
  hospital, as the table's own RLS policy decides.
- ``consent_report`` -- every patient of the hospital (in the caller's reach)
  with her current answer per consent purpose (granted / withdrawn /
  ``never asked`` -- never asked means no), and the counts per purpose. The
  enrolment consent date (``Patient.consent_date``) is its own column.

Every query names the hospital explicitly (the worker runs under the bypass).
"""

from __future__ import annotations

from momcare_platform.core.organization.models import AuditLog
from momcare_platform.core.patients.models import CONSENT_PURPOSE_CHOICES, PatientConsent
from momcare_platform.modules.pregnancy.reports.executive import patients
from momcare_platform.modules.pregnancy.reports.scope import Period, ReportScope

MAX_AUDIT_ROWS = 50_000
NEVER_ASKED = "never asked"

AUDIT_HEADER = ["When (UTC)", "User email", "User role", "Action", "Resource", "Record id", "Endpoint", "IP address"]


def audit_rows(scope: ReportScope, period: Period) -> tuple[list[list[str]], bool]:
    rows = list(
        AuditLog.objects.filter(
            user__organization_id=scope.organization_id, timestamp__gte=period.since, timestamp__lt=period.until
        )
        .select_related("user", "user__role")
        .order_by("-timestamp", "-pk")[: MAX_AUDIT_ROWS + 1]
    )
    truncated = len(rows) > MAX_AUDIT_ROWS
    return [
        [
            row.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
            row.user.email if row.user else "",
            row.user.role.code if row.user and row.user.role else "",
            row.action,
            row.resource,
            row.resource_id,
            row.endpoint,
            row.ip_address or "",
        ]
        for row in rows[:MAX_AUDIT_ROWS]
    ], truncated


def consent_header() -> list[str]:
    return ["MRN", "First name", "Last name", "Patient active", "Enrolment consent date"] + [
        label for _code, label in CONSENT_PURPOSE_CHOICES
    ]


def consent_tables(scope: ReportScope) -> tuple[list[str], list[tuple[list[str], list[list[str]]]]]:
    """(lines, [(counts table), (per-patient table)]). Two queries."""
    people = list(patients(scope).order_by("last_name", "first_name", "pk"))
    answers: dict = {}
    for row in PatientConsent.objects.filter(
        organization_id=scope.organization_id, patient_id__in=[p.pk for p in people]
    ).values("patient_id", "purpose", "status", "changed_at"):
        answers[(row["patient_id"], row["purpose"])] = row
    per_patient = []
    counts = {code: {"granted": 0, "withdrawn": 0, NEVER_ASKED: 0} for code, _ in CONSENT_PURPOSE_CHOICES}
    for person in people:
        cells = [
            person.mrn or "",
            person.first_name,
            person.last_name,
            "yes" if person.is_active else "no",
            person.consent_date.isoformat() if person.consent_date else "",
        ]
        for code, _label in CONSENT_PURPOSE_CHOICES:
            answer = answers.get((person.pk, code))
            if answer is None:
                counts[code][NEVER_ASKED] += 1
                cells.append(NEVER_ASKED)
            else:
                counts[code][answer["status"]] = counts[code].get(answer["status"], 0) + 1
                cells.append(f"{answer['status']} {answer['changed_at']:%Y-%m-%d}")
        per_patient.append(cells)
    count_rows = [
        [label, str(counts[code]["granted"]), str(counts[code]["withdrawn"]), str(counts[code][NEVER_ASKED])]
        for code, label in CONSENT_PURPOSE_CHOICES
    ]
    lines = [
        f"Patients: {len(people)}",
        "Each purpose shows her current answer and when it was given; 'never asked' means no (D22).",
    ]
    return lines, [
        (["Purpose", "Granted", "Withdrawn", "Never asked"], count_rows),
        (consent_header(), per_patient),
    ]
