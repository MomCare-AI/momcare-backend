"""Compliance in the console (Phase 23, design A8).

- ``export_activity`` -- the platform admin's own activity log
  (``PlatformAuditLog``) as a CSV file, stored privately through
  ``store_generated`` (``MediaAsset(category=compliance_export)``, no hospital:
  only the console's bypass path reaches it), leaving only by the 5-minute
  signed link, expiring after the ``report_exports`` retention period. At most
  ``MAX_EXPORT_ROWS`` rows (a narrower filter for more). Formula-safe cells.
- ``consent_counts`` -- consent answers by purpose and status, platform-wide
  (or for one hospital): **counts only**. The console never returns a person's
  consent, name or record (design: the console never returns personal or
  clinical data); a hospital's per-patient consent report is the hospital
  administrator's own export (``consent_report``).
"""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Count
from django.utils import timezone

from momcare_platform.core.common import retention
from momcare_platform.core.common.csvsafe import csv_bytes

MAX_EXPORT_ROWS = 50_000

ACTIVITY_HEADER = [
    "When (UTC)",
    "Actor email",
    "Action",
    "Target type",
    "Target id",
    "Target",
    "Hospital id",
    "Note",
    "Details",
    "IP address",
]


def export_activity(queryset, *, by, filters: dict) -> tuple:
    """(asset, row_count, truncated). ``queryset`` is already filtered."""
    import json  # noqa: PLC0415

    from momcare_platform.core.media.models import MediaAsset  # noqa: PLC0415
    from momcare_platform.core.media.services import store_generated  # noqa: PLC0415

    rows = list(queryset.order_by("-created_at", "-id")[: MAX_EXPORT_ROWS + 1])
    truncated = len(rows) > MAX_EXPORT_ROWS
    rows = rows[:MAX_EXPORT_ROWS]
    now = timezone.now()
    lines = [
        ["MomCare platform activity log"],
        [f"Generated {now:%Y-%m-%d %H:%M} UTC by {by.email}"],
        [f"Filters: {json.dumps(filters, sort_keys=True, default=str)}"],
        [f"Rows: {len(rows)}" + (f" (truncated at {MAX_EXPORT_ROWS}; narrow the filter)" if truncated else "")],
        [],
        ACTIVITY_HEADER,
    ]
    for row in rows:
        lines.append(
            [
                row.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                row.actor_email,
                row.action,
                row.target_type,
                row.target_id,
                row.target_label,
                str(row.organization_id or ""),
                row.note,
                json.dumps(row.metadata, sort_keys=True, default=str) if row.metadata else "",
                row.ip_address or "",
            ]
        )
    asset = store_generated(
        csv_bytes(lines),
        filename=f"momcare-platform-activity-{now:%Y%m%d-%H%M}.csv",
        mime_type="text/csv",
        extension="csv",
        organization=None,
        created_by=by,
        category=MediaAsset.CATEGORY_COMPLIANCE_EXPORT,
        purpose=MediaAsset.PURPOSE_REPORT_EXPORT,
        expires_at=now + timedelta(hours=retention.effective("report_exports")),
    )
    return asset, len(rows), truncated


def consent_counts(*, organization_id=None) -> dict:
    """Current answers by purpose and status (two queries). ``never_asked`` is
    not counted: without a denominator per purpose it would be a guess."""
    from momcare_platform.core.patients.models import (  # noqa: PLC0415
        CONSENT_PURPOSE_CHOICES,
        CONSENT_STATUS_CHOICES,
        PatientConsent,
    )

    consents = PatientConsent.objects.all()
    if organization_id is not None:
        consents = consents.filter(organization_id=organization_id)
    counts = {
        (row["purpose"], row["status"]): row["n"]
        for row in consents.values("purpose", "status").annotate(n=Count("pk")).order_by()
    }
    before_enrolment = dict(
        consents.filter(organization__isnull=True).values_list("purpose").annotate(n=Count("pk")).order_by()
    )
    purposes = []
    for code, label in CONSENT_PURPOSE_CHOICES:
        row: dict[str, object] = {"purpose": code, "label": label}
        for status_code, _ in CONSENT_STATUS_CHOICES:
            row[status_code] = counts.get((code, status_code), 0)
        row["recorded_before_enrolment"] = before_enrolment.get(code, 0) if organization_id is None else None
        purposes.append(row)
    return {
        "scope": "hospital" if organization_id is not None else "platform",
        "organization_id": str(organization_id) if organization_id is not None else None,
        "purposes": purposes,
        "notes": [
            "Current answers only (the latest per woman and purpose); every change is kept as an event.",
            "Counts only: the console never shows whose consent it is. A hospital's per-patient consent report is "
            "its administrator's export (report consent_report).",
            "Women never asked are not counted (no denominator per purpose): never asked means no.",
        ],
    }
