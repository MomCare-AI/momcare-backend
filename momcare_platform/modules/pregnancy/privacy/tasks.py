"""Celery task for Phase 13's data export (queue ``default``: no route matches
``privacy.*``). A worker has no request: the export row is loaded by id under
``bypass_rls()`` and everything the builder reads filters on that row's user."""

from __future__ import annotations

from celery import shared_task

from momcare_platform.core.common.rls import bypass_rls


@shared_task(name="privacy.build_data_export", soft_time_limit=8 * 60, time_limit=10 * 60)
def build_data_export_task(export_id: str) -> None:
    from momcare_platform.modules.pregnancy.privacy.data_export import run_export  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.privacy.models import PatientDataExport  # noqa: PLC0415

    with bypass_rls():
        export = PatientDataExport.objects.select_related("user").filter(pk=export_id).first()
        if export is not None:
            run_export(export)
