"""Meal-photo analysis on a worker (Phase 14, MC-020).

``ai.analyse_meal_photo`` is routed to the ``ai`` queue by its name
(``CELERY_TASK_ROUTES``). Queued only through ``services.request_analysis``
(via ``core.common.tasks.enqueue``); with no broker the same analysis runs
inline in the upload request. A worker has no tenant, so the photo is loaded
by id under ``bypass_rls()`` like every other worker task.
"""

from __future__ import annotations

from celery import shared_task

from momcare_platform.core.common.rls import bypass_rls


@shared_task(name="ai.analyse_meal_photo", soft_time_limit=120, time_limit=150)
def analyse_meal_photo_task(photo_id: str) -> None:
    from momcare_platform.modules.pregnancy.nutrition.models import MealPhoto  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.nutrition.services import analyse_photo  # noqa: PLC0415

    with bypass_rls():
        photo = MealPhoto.objects.select_related("asset", "patient").filter(pk=photo_id).first()
        if photo is not None:
            analyse_photo(photo)
