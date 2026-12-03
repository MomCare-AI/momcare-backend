"""Celery tasks for Phase 12.

``reports.build_export`` runs on the ``default`` queue (no route matches
``reports.*``); ``ai.population_insight`` on the ``ai`` queue (``ai.*``). A
worker has no request, so both load their row by id under ``bypass_rls()``;
everything they read afterwards filters on that row's organisation (and the
export's frozen branches, the insight's clinician) explicitly.
"""

from __future__ import annotations

from celery import shared_task

from momcare_platform.core.common.rls import bypass_rls


@shared_task(name="reports.build_export", soft_time_limit=4 * 60, time_limit=5 * 60)
def build_export_task(export_id: str) -> None:
    from momcare_platform.modules.pregnancy.reports.exports import run_export  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.reports.models import ReportExport  # noqa: PLC0415

    with bypass_rls():
        export = ReportExport.objects.select_related("organization", "requested_by").filter(pk=export_id).first()
        if export is not None:
            run_export(export)


@shared_task(name="ai.population_insight", soft_time_limit=2 * 60, time_limit=3 * 60)
def population_insight_task(insight_id: str) -> None:
    from momcare_platform.modules.pregnancy.reports.insight import generate_insight  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.reports.models import PopulationInsight  # noqa: PLC0415

    with bypass_rls():
        insight = PopulationInsight.objects.select_related("user").filter(pk=insight_id).first()
        if insight is not None:
            generate_insight(insight)


@shared_task(name="reports.build_printout", soft_time_limit=2 * 60, time_limit=3 * 60)
def build_printout_task(printout_id: str) -> None:
    """Phase 18 (design C9): an antenatal card or discharge summary PDF. Loaded
    by id under the bypass; everything it reads names the printout's own
    hospital and pregnancy."""
    from momcare_platform.modules.pregnancy.reports.models import PatientPrintout  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.reports.printouts import run_printout  # noqa: PLC0415

    with bypass_rls():
        printout = (
            PatientPrintout.objects.select_related("organization", "patient", "pregnancy", "requested_by")
            .filter(pk=printout_id)
            .first()
        )
        if printout is not None:
            run_printout(printout)
