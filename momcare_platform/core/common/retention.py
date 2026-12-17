"""How long each kind of data is kept (Phase 23, design A8): the one catalogue,
and the only reader of the editable periods.

Two kinds of rule:

- **Fixed** -- set by a clinical, legal or privacy decision and never changed
  from the console: clinical records are never deleted (a correction is a new
  row), audit logs are kept, a pre-fill upload nobody saved goes after 24 hours
  (D22), an email body is cleared once its send was attempted (P1);
- **Operational** -- a platform admin may change them inside the code's
  minimum and maximum (``PUT /api/platform-admin/retention/{key}/``, audited).
  No override = the environment's value (``DJANGO_MOMCARE_*``, DEPLOY.md).

The prune commands, the media cleanup and every generated file read
``effective(key)`` when they run, so a change applies from the next run (a
file already generated keeps the expiry it was given).

Read straight from the table on each call (no cache): it is one indexed read
per prune run or generated file, and a cached override would outlive a
change or a test's rollback.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.apps import apps
from django.conf import settings


@dataclass(frozen=True)
class DataClass:
    key: str
    label: str
    rule: str
    unit: str | None = None  # "days" | "hours" for a period
    setting: str | None = None  # the environment default (settings name)
    minimum: int | None = None
    maximum: int | None = None
    enforced_by: str = ""

    @property
    def editable(self) -> bool:
        return self.minimum is not None


CATALOGUE: tuple[DataClass, ...] = (
    DataClass(
        "clinical_records",
        "Clinical records",
        "Never deleted. Readings, risk assessments and verified lab results are never edited: a correction is a "
        "new row. A closed account keeps its clinical record (Phase 13).",
    ),
    DataClass(
        "audit_logs",
        "Audit logs",
        "Kept: the hospitals' access log and the platform admin's activity log are append-only.",
    ),
    DataClass(
        "consents",
        "Consent records",
        "Kept: every consent answer and its history (append-only events).",
    ),
    DataClass(
        "ai_usage",
        "AI usage records",
        "Kept: counts, tokens and reported cost per call (never a prompt or an answer), the billing history.",
    ),
    DataClass(
        "notifications_read",
        "Read notifications",
        "Deleted this long after they were read; unread ones are kept.",
        unit="days",
        setting="MOMCARE_NOTIFICATION_RETENTION_DAYS",
        minimum=30,
        maximum=3650,
        enforced_by="manage.py prune_notifications",
    ),
    DataClass(
        "auth_events",
        "Sign-in events",
        "Deleted this long after they happened (the security centre's history).",
        unit="days",
        setting="MOMCARE_AUTH_EVENT_RETENTION_DAYS",
        minimum=30,
        maximum=730,
        enforced_by="manage.py prune_auth_events (beat users.prune_auth_events)",
    ),
    DataClass(
        "ambulance_positions",
        "Ambulance positions",
        "A finished case's fixes are deleted this long after it ended, keeping its first and last point.",
        unit="days",
        setting="MOMCARE_AMBULANCE_POSITION_RETENTION_DAYS",
        minimum=7,
        maximum=365,
        enforced_by="manage.py prune_ambulance_positions (beat)",
    ),
    DataClass(
        "report_exports",
        "Report exports, invoices and compliance exports",
        "Generated files expire this long after they are made (the record stays; the file can be made again).",
        unit="hours",
        setting="MOMCARE_REPORT_EXPORT_HOURS",
        minimum=1,
        maximum=168,
        enforced_by="manage.py cleanup_media (beat media.cleanup)",
    ),
    DataClass(
        "printouts",
        "Antenatal cards and discharge summaries",
        "The printable PDF expires this long after it is made.",
        unit="hours",
        setting="MOMCARE_PRINTOUT_HOURS",
        minimum=1,
        maximum=168,
        enforced_by="manage.py cleanup_media",
    ),
    DataClass(
        "data_exports",
        "Her data exports",
        "Her own data export file expires this long after it is made.",
        unit="hours",
        setting="MOMCARE_DATA_EXPORT_HOURS",
        minimum=1,
        maximum=168,
        enforced_by="manage.py cleanup_media",
    ),
    DataClass(
        "deleted_documents",
        "Deleted documents' files",
        "A deleted document's bytes are removed this long after the deletion (a mistaken delete can be undone "
        "until then); the row stays as the record of what existed.",
        unit="days",
        setting="MOMCARE_MEDIA_DELETE_GRACE_DAYS",
        minimum=1,
        maximum=90,
        enforced_by="manage.py cleanup_media",
    ),
    DataClass(
        "unattached_uploads",
        "Unsaved uploads",
        "A pre-fill upload or meal photo nobody saved is deleted after 24 hours (her consent decision, D22).",
        unit="hours",
        setting="MOMCARE_MEDIA_UNATTACHED_HOURS",
        enforced_by="manage.py cleanup_media",
    ),
    DataClass(
        "bulk_import_files",
        "Bulk onboarding files",
        "The uploaded CSV is deleted 24 hours after the upload; the import's report (no values) stays.",
        unit="hours",
        enforced_by="manage.py cleanup_media",
    ),
    DataClass(
        "email_bodies",
        "Email bodies",
        "Cleared once the send was attempted; the outbox keeps who, when and the outcome (P1).",
    ),
)
BY_KEY: dict[str, DataClass] = {item.key: item for item in CATALOGUE}
EDITABLE_KEYS = tuple(item.key for item in CATALOGUE if item.editable)
BULK_IMPORT_FILE_HOURS = 24


class UnknownRetention(KeyError):
    pass


def get(key: str) -> DataClass:
    try:
        return BY_KEY[key]
    except KeyError:
        raise UnknownRetention(key) from None


def default(key: str) -> int | None:
    item = get(key)
    if key == "bulk_import_files":
        return BULK_IMPORT_FILE_HOURS
    return int(getattr(settings, item.setting)) if item.setting else None


def overrides() -> dict[str, int]:
    model = apps.get_model("platform_admin", "RetentionSetting")
    return dict(model.objects.filter(key__in=EDITABLE_KEYS).values_list("key", "value"))


def _clamp(item, value: int) -> int:
    return min(max(value, item.minimum or 0), item.maximum or value)


def effective(key: str) -> int:
    """The period in force for ``key`` (an override inside its bounds, else the
    environment's value)."""
    item = get(key)
    value = default(key)
    if item.editable:
        model = apps.get_model("platform_admin", "RetentionSetting")
        stored = model.objects.filter(key=key).values_list("value", flat=True).first()
        if stored is not None:
            value = int(stored)
        if value is not None:
            # Clamped on read, whatever its source (review batch 50: an
            # environment value of 1 day pruned notifications the catalogue
            # keeps at least 30): a bound tightened in code wins too.
            value = _clamp(item, value)
    if value is None:
        raise UnknownRetention(f"{key} has no period")
    return value


def rows() -> list[dict]:
    """The read model the console shows: every data class, its rule and, for a
    period, the value in force and where it comes from."""
    stored = overrides()
    out = []
    for item in CATALOGUE:
        period = default(item.key)
        source = "environment" if item.setting else ("code" if period is not None else None)
        if item.key in stored:
            period = stored[item.key]
            source = "console"
        if period is not None and item.editable:
            period = _clamp(item, period)
        out.append(
            {
                "key": item.key,
                "label": item.label,
                "rule": item.rule,
                "unit": item.unit,
                "value": period,
                "source": source,
                "default": default(item.key),
                "editable": item.editable,
                "minimum": item.minimum,
                "maximum": item.maximum,
                "enforced_by": item.enforced_by,
            }
        )
    return out
