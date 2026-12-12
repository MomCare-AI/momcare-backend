"""Bulk onboarding by CSV (Phase 23, design A7): web ``Bulk Onboarding`` folder.

- ``GET  /api/bulk-imports/templates/`` -- the columns of each kind, described;
- ``GET  /api/bulk-imports/templates/{staff|patients}/`` -- the CSV header;
- ``POST /api/bulk-imports/`` -- multipart ``file`` + ``kind``: the upload and its
  **dry run** (202; nothing is created);
- ``GET  /api/bulk-imports/`` and ``/{id}/`` -- the jobs and their reports;
- ``POST /api/bulk-imports/{id}/run/`` -- onboard the rows of a clean dry run;
- ``GET  /api/bulk-imports/{id}/report/`` -- the report as CSV (no values).

Hospital administrators only (``IsHospitalAdmin``), feature ``bulk_import``.
Scoped to the caller's hospital before any lookup: another hospital's job is a
404.
"""

from __future__ import annotations

from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from momcare_platform.core.bulk_import import services
from momcare_platform.core.bulk_import.models import ImportJob
from momcare_platform.core.common.gating import FeatureGatedView
from momcare_platform.core.common.pagination import DefaultPagination
from momcare_platform.core.common.parsers import SafeFormParser, SafeMultiPartParser
from momcare_platform.core.common.permissions import IsHospitalAdmin
from momcare_platform.core.common.scoping import OrganizationScopedQuerysetMixin

NOT_FOUND = {"detail": "Import not found."}
KINDS = dict(ImportJob.KIND_CHOICES)


def job_payload(job: ImportJob) -> dict:
    section = "run" if job.has_run else "dry_run"
    return {
        "id": str(job.pk),
        "kind": job.kind,
        "status": job.status,
        "status_label": job.get_status_display(),
        "original_filename": job.original_filename,
        "row_count": job.row_count,
        "valid_count": job.valid_count,
        "error_count": job.error_count,
        "created_count": job.created_count,
        "failed_count": job.failed_count,
        "can_run": job.status == ImportJob.STATUS_VALIDATED and not job.has_run,
        "file_expires_at": job.file.expires_at if job.file_id and job.file else None,
        "created_at": job.created_at,
        "ran_at": job.ran_at,
        # Row numbers, statuses and messages: never a value from the file.
        "report": {"stage": section, "rows": (job.report or {}).get(section, [])},
        "dry_run_report": (job.report or {}).get("dry_run", []) if job.has_run else None,
    }


class BulkImportView(FeatureGatedView, OrganizationScopedQuerysetMixin, APIView):
    feature_key = "bulk_import"
    permission_classes = [IsAuthenticated, IsHospitalAdmin]

    def jobs(self):
        return self.scope_to_organization(ImportJob.objects.select_related("file"))

    def job_or_none(self, job_id):
        import uuid  # noqa: PLC0415

        try:
            pk = uuid.UUID(str(job_id))
        except ValueError:
            return None
        return self.jobs().filter(pk=pk).first()


class TemplateListView(BulkImportView):
    def get(self, request):
        return Response(
            {
                "kinds": [
                    {
                        "kind": kind,
                        "label": KINDS[kind],
                        "columns": [
                            {"name": c.name, "required": c.required, "description": c.description}
                            for c in services.COLUMNS[kind]
                        ],
                    }
                    for kind in (ImportJob.KIND_STAFF, ImportJob.KIND_PATIENTS)
                ],
                "limits": services.settings_summary(),
                "notes": [
                    "Every upload is checked first (a dry run): nothing is created until you run a file with no errors.",
                    "Consents cannot be imported: each woman's consent is recorded with her, purpose by purpose.",
                    "Staff are invited by email to set their own password; nobody is given one.",
                ],
            }
        )


class TemplateView(BulkImportView):
    def get(self, request, kind):
        if kind not in KINDS:
            return Response({"detail": "No such template."}, status=status.HTTP_404_NOT_FOUND)
        response = HttpResponse(services.template_bytes(kind), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="momcare-{kind}-template.csv"'
        return response


class ImportListCreateView(BulkImportView):
    parser_classes = [SafeMultiPartParser, SafeFormParser]

    def get(self, request):
        paginator = DefaultPagination()
        page = paginator.paginate_queryset(self.jobs().order_by("-created_at", "pk"), request, view=self)
        return paginator.get_paginated_response([job_payload(job) for job in page])

    def post(self, request):
        kind = (request.data.get("kind") or "").strip()
        upload = request.FILES.get("file")
        errors = {}
        if kind not in KINDS:
            errors["kind"] = [f"One of: {', '.join(KINDS)}."]
        if upload is None:
            errors["file"] = ["Attach the CSV file as 'file'."]
        elif upload.size > services.MAX_BYTES:
            errors["file"] = ["The file is larger than 1 MB; split it into smaller files."]
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)
        try:
            job = services.create_job(kind=kind, data=upload.read(), filename=upload.name or "", request=request)
        except services.ImportRefused as exc:
            return Response({"file": [str(exc)], "code": exc.code}, status=exc.status)
        return Response(job_payload(job), status=status.HTTP_202_ACCEPTED)


class ImportDetailView(BulkImportView):
    def get(self, request, job_id):
        job = self.job_or_none(job_id)
        if job is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(job_payload(job))


class ImportRunView(BulkImportView):
    def post(self, request, job_id):
        job = self.job_or_none(job_id)
        if job is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            job = services.run_job(job, request)
        except services.ImportRefused as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=exc.status)
        return Response(job_payload(self.job_or_none(job.pk)))


class ImportReportView(BulkImportView):
    def get(self, request, job_id):
        job = self.job_or_none(job_id)
        if job is None:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        response = HttpResponse(services.report_bytes(job), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="momcare-import-{job.pk}-report.csv"'
        return response
