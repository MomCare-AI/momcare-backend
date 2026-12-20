"""Bulk onboarding by CSV (Phase 23, design A7).

**Every row goes through the single endpoints' own rules.** A staff row is
validated by ``StaffOnboardSerializer`` and created by ``onboard_staff`` plus
the same invitation email (passwordless, a one-time link: an administrator
never gives anyone a password); a patient row is validated by
``PatientCreateSerializer`` (D20 first-visit labs, the per-hospital MRN and
national-ID checks, the care team's hospital, role and capacity) and created by
``onboard_patient``. Consents are **not** importable -- each woman's consent is
recorded per purpose by her or by staff with her; only the general enrolment
consent date (``consent_date``) is a column, as on the form.

**The dry run calls no service** (``validate_file``): parsing, the serializers'
validation and their uniqueness probes, plus duplicates within the file.
Nothing is created, no email leaves, no AI summary is asked for -- a
rolled-back transaction would not be enough, because ``onboard_patient`` runs
the AI summary inline when there is no broker. ``run_job`` is allowed only
after a dry run that found **no** error (a partial import would leave a
half-loaded file whose corrected copy then duplicates the rows already in),
reads the same stored bytes (SHA-256 checked again), validates each row again
(something may have changed since) and onboards it in its own savepoint.
Patients are created with ``schedule_summary=False``: the summaries come from
the existing ``ai-sweeps`` cron, never 200 AI calls inside one request. A severe
first-visit value raises its alert exactly as it would from the form.

**The report never echoes a value** (row numbers, columns and messages only),
and a message that would repeat a cell is replaced by a generic one.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ErrorDetail

from momcare_platform.core.bulk_import.models import ImportJob
from momcare_platform.core.common import retention
from momcare_platform.core.common.csvsafe import csv_bytes
from momcare_platform.core.common.tasks import ai_work_deferred

logger = logging.getLogger(__name__)

MAX_BYTES = 1024 * 1024
MAX_ROWS = 200
LIST_SEPARATOR = ";"


@dataclass(frozen=True)
class Column:
    name: str
    required: bool
    description: str


STAFF_COLUMNS: tuple[Column, ...] = (
    Column("email", True, "Their work email: the invitation goes there, and it is their sign-in."),
    Column("first_name", False, "First name."),
    Column("last_name", False, "Last name."),
    Column("phone", False, "Contact number (not a sign-in). Unique on the platform."),
    Column("role_code", True, "provider, nurse, care_manager or hospital_admin."),
    Column(
        "locations",
        False,
        "Branch names (or ids) separated by ';'. Required for provider, nurse and care_manager.",
    ),
)
PATIENT_COLUMNS: tuple[Column, ...] = (
    Column("mrn", False, "Your hospital's record number (unique at your hospital)."),
    Column("first_name", True, "First name."),
    Column("last_name", False, "Last name."),
    Column("date_of_birth", False, "YYYY-MM-DD. Required while strict onboarding is on (the risk model's age)."),
    Column("phone", False, "Her phone number."),
    Column("national_id", False, "National identity number (unique at your hospital)."),
    Column("blood_group", False, "e.g. B+."),
    Column("address_line1", True, "Address line 1."),
    Column("address_line2", True, "Address line 2."),
    Column("city", True, "City."),
    Column("state", True, "State / province."),
    Column("postal_code", True, "Postal code."),
    Column("country_code", True, "ISO 3166-1 alpha-2, e.g. PK."),
    Column("consent_date", False, "YYYY-MM-DD: when she agreed to be monitored (the general enrolment consent)."),
    Column("emergency_contact_name", False, "Her primary emergency contact's name."),
    Column("emergency_contact_relation", False, "Their relation to her."),
    Column("emergency_contact_phone", False, "Their phone number."),
    Column("lmp", False, "Last menstrual period, YYYY-MM-DD. LMP or EDD opens her current pregnancy."),
    Column("edd", False, "Estimated delivery date, YYYY-MM-DD."),
    Column("gravida", False, "Number of pregnancies including this one."),
    Column("para", False, "Number of births after 24 weeks."),
    Column("provider_email", False, "Her provider's work email (a provider of your hospital)."),
    Column("nurse_email", False, "Her nurse's work email."),
    Column("care_manager_email", False, "Her care manager's work email."),
    Column("hemoglobin", False, "First-visit hemoglobin, g/dL (required with a pregnancy while strict)."),
    Column("blood_glucose", False, "First-visit blood glucose, mg/dL."),
    Column("glucose_context", False, "fasting, random or post_meal."),
    Column("labs_measured_at", False, "When the samples were taken (ISO date-time); default now."),
)
COLUMNS = {ImportJob.KIND_STAFF: STAFF_COLUMNS, ImportJob.KIND_PATIENTS: PATIENT_COLUMNS}

# Serializer paths -> the CSV column a person fixes.
_FIELD_TO_COLUMN = {
    "pregnancy.lmp": "lmp",
    "pregnancy.edd": "edd",
    "pregnancy.gravida": "gravida",
    "pregnancy.para": "para",
    "pregnancy.provider": "provider_email",
    "pregnancy.nurse": "nurse_email",
    "pregnancy.care_manager": "care_manager_email",
    "pregnancy.non_field_errors": "lmp",
    "first_visit_labs.hemoglobin": "hemoglobin",
    "first_visit_labs.blood_glucose": "blood_glucose",
    "first_visit_labs.glucose_context": "glucose_context",
    "first_visit_labs.measured_at": "labs_measured_at",
    "country": "country_code",
    "non_field_errors": "row",
}
GENERIC_MESSAGE = "This value is not valid."


class ImportRefused(Exception):
    def __init__(self, message: str, code: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass
class RowResult:
    row: int
    status: str  # ok | error | created | failed
    errors: dict[str, list[str]] = field(default_factory=dict)
    email_status: str | None = None

    def as_dict(self) -> dict:
        body: dict = {"row": self.row, "status": self.status, "errors": self.errors}
        if self.email_status is not None:
            body["email_status"] = self.email_status
        return body


# ── The file ─────────────────────────────────────────────────────────────────


def check_bytes(data: bytes) -> str:
    """UTF-8 (an optional BOM), at most 1 MB, no NUL bytes. Returns the text."""
    if not data:
        raise ImportRefused("The file is empty.", "empty_file")
    if len(data) > MAX_BYTES:
        raise ImportRefused("The file is larger than 1 MB; split it into smaller files.", "file_too_large")
    if b"\x00" in data:
        raise ImportRefused("This is not a text CSV file.", "not_csv")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportRefused("Save the file as CSV UTF-8 and upload it again.", "not_utf8") from None


def parse(kind: str, text: str) -> list[tuple[int, dict[str, str]]]:
    """(line number, {column: cell}) for each data row; blank lines skipped.
    The header must name only known columns and every required one."""
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        raise ImportRefused("The file has no header row.", "no_header") from None
    except csv.Error:
        raise ImportRefused("The file is not a readable CSV.", "not_csv") from None
    if len(header) > 4 * len(COLUMNS[kind]):
        # A header of 100,000 copies of one column made the duplicate check
        # below quadratic: minutes of CPU per upload.
        raise ImportRefused("The header has far more columns than the template.", "unknown_columns")
    names = [cell.strip().lower() for cell in header]
    known = {column.name for column in COLUMNS[kind]}
    unknown = [name for name in names if name and name not in known]
    if unknown and not any(name in known for name in names):
        # No template column at all: the first row is data (a file saved
        # without its header). Its cells are a woman's name, phone, ID --
        # never repeated back.
        raise ImportRefused(
            "The first row must be the template's header row. Download the template for the columns.",
            "unknown_columns",
        )
    if unknown:
        raise ImportRefused(
            f"Unknown column(s): {', '.join(sorted(set(unknown)))[:300]}. Download the template for the columns.",
            "unknown_columns",
        )
    counts = Counter(name for name in names if name)
    duplicated = sorted(name for name, n in counts.items() if n > 1)
    if duplicated:
        raise ImportRefused(f"Column(s) given twice: {', '.join(duplicated)}.", "duplicate_columns")
    missing = [column.name for column in COLUMNS[kind] if column.required and column.name not in names]
    if missing:
        raise ImportRefused(f"Missing required column(s): {', '.join(missing)}.", "missing_columns")
    rows = []
    try:
        # The spreadsheet's row number: the header is row 1, each record one
        # row after it. ``reader.line_num`` counts physical lines, so a line
        # break inside a cell pushed every later row's number down.
        for line, cells in enumerate(reader, start=2):
            if not any(cell.strip() for cell in cells):
                continue
            if len(cells) > len(names):
                rows.append((line, {"__too_many_cells__": "1"}))
                continue
            rows.append((line, {name: cell.strip() for name, cell in zip(names, cells, strict=False) if name}))
            if len(rows) > MAX_ROWS:
                raise ImportRefused(f"At most {MAX_ROWS} rows per file; split it into smaller files.", "too_many_rows")
    except csv.Error:
        raise ImportRefused("The file is not a readable CSV.", "not_csv") from None
    if not rows:
        raise ImportRefused("The file has a header but no rows.", "no_rows")
    return rows


# ── One row ──────────────────────────────────────────────────────────────────


def _flatten(detail, prefix: str = "") -> list[tuple[str, ErrorDetail | str]]:
    out: list[tuple[str, ErrorDetail | str]] = []
    if isinstance(detail, dict):
        for key, inner in detail.items():
            out += _flatten(inner, f"{prefix}{key}." if prefix or key else "")
    elif isinstance(detail, list):
        for index, inner in enumerate(detail):
            if isinstance(inner, (dict, list)):
                out += _flatten(inner, f"{prefix}{index}.")
            else:
                out.append((prefix.rstrip(".") or "non_field_errors", inner))
    else:
        out.append((prefix.rstrip(".") or "non_field_errors", detail))
    return out


def clean_errors(detail, cells: dict[str, str]) -> dict[str, list[str]]:
    """Field errors keyed by CSV column, **never echoing a value**: a message
    that contains any of the row's cells is replaced by a generic one."""
    values = [value for value in cells.values() if value and len(value) >= 2]
    errors: dict[str, list[str]] = {}
    for path, message in _flatten(detail):
        column = _FIELD_TO_COLUMN.get(path, path.split(".")[-1] if path.startswith("pregnancy.") else path)
        text = str(message)
        if any(value.lower() in text.lower() for value in values):
            text = GENERIC_MESSAGE
        errors.setdefault(column, [])
        if text not in errors[column]:
            errors[column].append(text)
    return errors


def _split(value: str) -> list[str]:
    return [part.strip() for part in value.split(LIST_SEPARATOR) if part.strip()]


def staff_payload(cells: dict[str, str], organization) -> tuple[dict, dict[str, list[str]]]:
    from momcare_platform.core.locations.models import Location  # noqa: PLC0415

    payload: dict[str, object] = {
        key: cells.get(key, "") for key in ("email", "first_name", "last_name", "phone", "role_code")
    }
    errors: dict[str, list[str]] = {}
    ids = []
    for part in _split(cells.get("locations", "")):
        try:
            location = Location.objects.filter(organization=organization, pk=uuid.UUID(part)).first()
        except ValueError:
            location = Location.objects.filter(organization=organization, name__iexact=part, is_active=True).first()
        if location is None:
            errors.setdefault("locations", ["No active branch with this name at your hospital."])
        else:
            ids.append(str(location.pk))
    payload["locations"] = list(dict.fromkeys(ids))
    return payload, errors


def _staff_pk(organization, email: str, column: str, errors: dict) -> str | None:
    from momcare_platform.core.staff.models import Staff  # noqa: PLC0415

    if not email:
        return None
    staff = (
        Staff.objects.filter(user__organization=organization, user__email__iexact=email, is_active=True)
        .values_list("pk", flat=True)
        .first()
    )
    if staff is None:
        errors.setdefault(column, ["No active staff member with this email at your hospital."])
        return None
    return str(staff)


def patient_payload(cells: dict[str, str], organization) -> tuple[dict, dict[str, list[str]]]:
    errors: dict[str, list[str]] = {}
    person = (
        "mrn",
        "first_name",
        "last_name",
        "date_of_birth",
        "phone",
        "national_id",
        "blood_group",
        "address_line1",
        "address_line2",
        "city",
        "state",
        "postal_code",
        "country_code",
        "consent_date",
        "emergency_contact_name",
        "emergency_contact_relation",
        "emergency_contact_phone",
    )
    payload: dict = {key: cells[key] for key in person if cells.get(key)}
    if cells.get("lmp") or cells.get("edd"):
        pregnancy: dict = {key: cells[key] for key in ("lmp", "edd", "gravida", "para") if cells.get(key)}
        for slot in ("provider", "nurse", "care_manager"):
            pk = _staff_pk(organization, cells.get(f"{slot}_email", ""), f"{slot}_email", errors)
            if pk:
                pregnancy[slot] = pk
        payload["pregnancy"] = pregnancy
    elif any(cells.get(f"{slot}_email") for slot in ("provider", "nurse", "care_manager")):
        errors["provider_email"] = ["A care team is set on a pregnancy: add lmp or edd too."]
    labs = {
        target: cells[source]
        for source, target in (
            ("hemoglobin", "hemoglobin"),
            ("blood_glucose", "blood_glucose"),
            ("glucose_context", "glucose_context"),
            ("labs_measured_at", "measured_at"),
        )
        if cells.get(source)
    }
    if labs:
        payload["first_visit_labs"] = labs
    return payload, errors


def validate_row(kind: str, cells: dict[str, str], request):
    """(serializer or None, payload, errors). Calls no service."""
    from momcare_platform.core.patients.api.serializers import PatientCreateSerializer  # noqa: PLC0415
    from momcare_platform.core.staff.api.serializers import StaffOnboardSerializer  # noqa: PLC0415

    if "__too_many_cells__" in cells:
        return None, {}, {"row": ["The row has more cells than the header has columns."]}
    organization = request.user.organization
    if kind == ImportJob.KIND_STAFF:
        payload, errors = staff_payload(cells, organization)
        serializer = StaffOnboardSerializer(data=payload, context={"request": request})
    else:
        payload, errors = patient_payload(cells, organization)
        serializer = PatientCreateSerializer(data=payload, context={"request": request})
    # A savepoint: a validation probe that fails at the database (never
    # expected) must not poison the rest of the file's checks.
    with transaction.atomic():
        valid = serializer.is_valid()
    if not valid:
        for column, messages in clean_errors(serializer.errors, cells).items():
            errors.setdefault(column, [])
            errors[column] += [m for m in messages if m not in errors[column]]
    return (serializer if valid and not errors else None), payload, errors


_UNIQUE_IN_FILE = {
    ImportJob.KIND_STAFF: ("email", "phone"),
    ImportJob.KIND_PATIENTS: ("mrn", "national_id"),
}


def duplicates_in_file(kind: str, rows: list[tuple[int, dict[str, str]]]) -> dict[int, dict[str, list[str]]]:
    """Rows repeating another row's unique value (compared case-insensitively):
    the database checks would pass both in a dry run and refuse the second."""
    seen: dict[tuple[str, str], int] = {}
    found: dict[int, dict[str, list[str]]] = {}
    for line, cells in rows:
        for column in _UNIQUE_IN_FILE[kind]:
            value = (cells.get(column) or "").strip().lower()
            if not value:
                continue
            first = seen.setdefault((column, value), line)
            if first != line:
                found.setdefault(line, {})[column] = [f"The same value is already on row {first} of this file."]
    return found


_CARE_TEAM_COLUMNS = ("provider_email", "nurse_email", "care_manager_email")


def over_capacity_in_file(rows, organization) -> dict[int, dict[str, list[str]]]:
    """Rows naming a clinician whose places the earlier rows of this file have
    already taken (review batch 63): each row was checked against the database
    alone, so a dry run passed a file that the run then half-loaded."""
    from momcare_platform.core.staff.models import Staff  # noqa: PLC0415

    remaining: dict[str, int | None] = {}
    found: dict[int, dict[str, list[str]]] = {}
    for line, cells in rows:
        named: dict[str, str] = {}
        for column in _CARE_TEAM_COLUMNS:
            email = (cells.get(column) or "").strip().lower()
            if email:
                named.setdefault(email, column)
        for email, column in named.items():
            if email not in remaining:
                staff = Staff.objects.filter(user__organization=organization, user__email__iexact=email).first()
                if staff is None or staff.max_patients is None:
                    remaining[email] = None
                else:
                    remaining[email] = max(staff.max_patients - staff.current_patient_count, 0)
            places = remaining[email]
            if places is None:
                continue
            if places <= 0:
                found.setdefault(line, {})[column] = [
                    "This staff member's remaining patient places are taken by earlier rows of this file."
                ]
            remaining[email] = places - 1
    return found


def validate_file(kind: str, rows, request) -> list[RowResult]:
    duplicates = duplicates_in_file(kind, rows)
    results = []
    valid_rows = []
    for line, cells in rows:
        _serializer, _payload, errors = validate_row(kind, cells, request)
        for column, messages in duplicates.get(line, {}).items():
            errors.setdefault(column, []).extend(messages)
        results.append(RowResult(line, "error" if errors else "ok", errors))
        if not errors:
            valid_rows.append((line, cells))
    if kind == ImportJob.KIND_PATIENTS:
        # Only rows that would be created take a place, in file order.
        crowded = over_capacity_in_file(valid_rows, request.user.organization)
        for result in results:
            for column, messages in crowded.get(result.row, {}).items():
                result.errors.setdefault(column, []).extend(messages)
                result.status = "error"
    return results


# ── The job ──────────────────────────────────────────────────────────────────


def store_file(data: bytes, *, filename: str, organization, by):
    from momcare_platform.core.media.models import MediaAsset  # noqa: PLC0415
    from momcare_platform.core.media.services import store_generated  # noqa: PLC0415

    return store_generated(
        data,
        filename=filename or "import.csv",
        mime_type="text/csv",
        extension="csv",
        organization=organization,
        created_by=by,
        category=MediaAsset.CATEGORY_BULK_IMPORT,
        purpose=MediaAsset.PURPOSE_BULK_IMPORT,
        expires_at=timezone.now() + timedelta(hours=retention.effective("bulk_import_files")),
    )


def create_job(*, kind: str, data: bytes, filename: str, request) -> ImportJob:
    """The upload and its dry run. Raises ``ImportRefused`` for a file that
    cannot be read at all (nothing is stored then)."""
    text = check_bytes(data)
    rows = parse(kind, text)
    results = validate_file(kind, rows, request)
    errors = sum(1 for result in results if result.status == "error")
    organization = request.user.organization
    asset = store_file(data, filename=filename, organization=organization, by=request.user)
    return ImportJob.objects.create(
        organization=organization,
        created_by=request.user,
        kind=kind,
        status=ImportJob.STATUS_INVALID if errors else ImportJob.STATUS_VALIDATED,
        file=asset,
        file_sha256=hashlib.sha256(data).hexdigest(),
        original_filename=(filename or "")[:120],
        row_count=len(results),
        valid_count=len(results) - errors,
        error_count=errors,
        report={"dry_run": [result.as_dict() for result in results]},
    )


def _create(kind: str, serializer, request):
    """The single endpoint's own service call for one validated row (the
    serializers read ``context['request'].user``: the administrator's own
    request, so the hospital and the role rules are theirs). Returns the new
    ``Staff`` for a staff row (its invitation is sent by the caller)."""
    from momcare_platform.core.patients.services import onboard_patient  # noqa: PLC0415
    from momcare_platform.core.staff.services import onboard_staff  # noqa: PLC0415

    organization = request.user.organization
    data = serializer.validated_data
    if kind == ImportJob.KIND_STAFF:
        staff = onboard_staff(
            organization=organization,
            email=data["email"],
            first_name=data.get("first_name", ""),
            last_name=data.get("last_name", ""),
            phone=data.get("phone", ""),
            role_code=data["role_code"],
            locations=data.get("locations") or [],
        )
        return staff
    patient_data, pregnancy_data = serializer.split()
    # Her first-visit reading is scored and alerts at once, as from the form;
    # only its AI work (summary, care plan) waits for the ai-sweeps cron.
    with ai_work_deferred():
        onboard_patient(
            organization=organization,
            patient_data=patient_data,
            pregnancy_data=pregnancy_data,
            first_visit_labs=data.get("first_visit_labs"),
            recorded_by=request.user,
            emergency_contacts=data.get("emergency_contacts"),
            schedule_summary=False,
        )
    return None


@transaction.atomic
def run_job(job: ImportJob, request) -> ImportJob:
    """Onboard every row of a clean dry run, each in its own savepoint."""
    from momcare_platform.core.common.mail import send_staff_invitation  # noqa: PLC0415
    from momcare_platform.core.patients.services import OnboardingError  # noqa: PLC0415
    from momcare_platform.core.staff.api.views import _set_password_url  # noqa: PLC0415

    # Locked alone (``of=self``): the file is a nullable relation, and Postgres
    # refuses FOR UPDATE on the nullable side of an outer join.
    job = ImportJob.objects.select_for_update(of=("self",)).select_related("file").get(pk=job.pk)
    if job.has_run:
        raise ImportRefused("This import has already been run.", "already_run", status=409)
    if job.status != ImportJob.STATUS_VALIDATED:
        raise ImportRefused(
            "The dry run found errors: fix the file and upload it again (nothing is imported from a file with "
            "errors).",
            "dry_run_has_errors",
            status=409,
        )
    asset = job.file
    if asset is None or not asset.has_file or (asset.expires_at and asset.expires_at <= timezone.now()):
        raise ImportRefused("The uploaded file has expired; upload it again.", "file_expired", status=409)
    with asset.file.open("rb") as handle:
        data = handle.read()
    if hashlib.sha256(data).hexdigest() != job.file_sha256:
        raise ImportRefused("The stored file does not match the one checked; upload it again.", "file_changed", 409)
    # Review batch 63: the same bytes uploaded twice made two clean dry runs,
    # and running both doubled the register (no MRN or national ID to collide).
    if (
        ImportJob.objects.filter(
            organization_id=job.organization_id, kind=job.kind, file_sha256=job.file_sha256, ran_at__isnull=False
        )
        .exclude(pk=job.pk)
        .exists()
    ):
        raise ImportRefused("This file has already been imported.", "already_imported", status=409)
    rows = parse(job.kind, check_bytes(data))
    results: list[RowResult] = []
    invitations = []
    for line, cells in rows:
        try:
            with transaction.atomic():
                serializer, _payload, errors = validate_row(job.kind, cells, request)
                if serializer is None:
                    results.append(RowResult(line, "failed", errors))
                    continue
                created = _create(job.kind, serializer, request)
        except OnboardingError as exc:
            results.append(RowResult(line, "failed", clean_errors({"row": [str(exc)]}, cells)))
            continue
        except Exception:
            # A bug, not a bad row: logged (path-free, no values), the row
            # reported, the rest of the file still imported.
            logger.exception("Bulk import %s: row %s could not be saved", job.pk, line)
            results.append(RowResult(line, "failed", {"row": ["Could not be saved (an unexpected error)."]}))
            continue
        result = RowResult(line, "created")
        if job.kind == ImportJob.KIND_STAFF and created is not None:
            # Sent once the whole run has committed (review batch 63): sent
            # here, inside the run's transaction, a later failure rolled the
            # accounts back after their invitations had gone out.
            invitations.append(created.user)
            result.email_status = "queued"
        results.append(result)
    failed = sum(1 for result in results if result.status == "failed")
    job.created_count = len(results) - failed
    job.failed_count = failed
    job.status = ImportJob.STATUS_COMPLETED_WITH_ERRORS if failed else ImportJob.STATUS_COMPLETED
    job.ran_at = timezone.now()
    job.ran_by = request.user
    job.report = {**(job.report or {}), "run": [result.as_dict() for result in results]}
    job.save()
    _tell(job)
    organization = request.user.organization

    def send_invitations():
        for user in invitations:
            send_staff_invitation(user, _set_password_url(user), organization)

    if invitations:
        transaction.on_commit(send_invitations)
    return job


def _tell(job: ImportJob) -> None:
    from momcare_platform.core.notifications.channels import notify  # noqa: PLC0415
    from momcare_platform.core.notifications.models import Notification  # noqa: PLC0415

    what = "staff invitations" if job.kind == ImportJob.KIND_STAFF else "patients"
    failed = f", {job.failed_count} not imported" if job.failed_count else ""
    notify(
        [job.ran_by],
        notification_type=Notification.TYPE_IMPORT_COMPLETED,
        text=f"Bulk import finished: {job.created_count} {what} created{failed}.",
        target_kind=Notification.TARGET_IMPORT_JOB,
        target_id=job.pk,
    )


# ── Files people download ────────────────────────────────────────────────────


def template_bytes(kind: str) -> bytes:
    return csv_bytes([[column.name for column in COLUMNS[kind]]])


def report_bytes(job: ImportJob) -> bytes:
    """The report as CSV: row, status, column, message (+ email status). No
    value from the file; every cell formula-safe."""
    section = "run" if job.has_run else "dry_run"
    rows = [["row", "status", "column", "message", "email_status"]]
    for result in (job.report or {}).get(section, []):
        errors = result.get("errors") or {}
        if not errors:
            rows.append([result["row"], result["status"], "", "", result.get("email_status", "")])
        for column, messages in errors.items():
            for message in messages:
                rows.append([result["row"], result["status"], column, message, result.get("email_status", "")])
    return csv_bytes(rows)


def settings_summary() -> dict:
    return {
        "max_bytes": MAX_BYTES,
        "max_rows": MAX_ROWS,
        "encoding": "UTF-8 (a byte-order mark is fine)",
        "list_separator": LIST_SEPARATOR,
        "strict_onboarding": settings.MOMCARE_STRICT_ONBOARDING,
    }
