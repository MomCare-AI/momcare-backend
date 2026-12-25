"""Her plan and what is left of her day: ``GET /api/my-plan/``."""

from __future__ import annotations

from rest_framework.response import Response

from momcare_platform.core.billing import plus
from momcare_platform.modules.pregnancy.assistant import throttles
from momcare_platform.modules.pregnancy.nutrition import services as nutrition
from momcare_platform.modules.pregnancy.shared import HerView


class MyPlanView(HerView):
    """``{plan, source, ends_on, today: {assistant, meal_scan}, plans: {free,
    plus}, payments_available}``. ``plan`` is free or plus; ``source`` says who
    gave Plus (hospital or personal). Each of ``today`` is ``{limit, used, left,
    resets_at}`` over a rolling 24 hours. Open before enrolment too."""

    def get(self, request):
        status = plus.plus_for(request.user)
        return Response(
            {
                "plan": status.plan,
                "source": status.source,
                "ends_on": status.ends_on,
                "today": {
                    plus.FEATURE_ASSISTANT: throttles.allowance(request, self, status.plan).payload(),
                    plus.FEATURE_MEAL_SCAN: nutrition.scan_allowance(request.user, status.plan).payload(),
                },
                "plans": {name: plus.plan_limits(name) for name in (plus.FREE, plus.PLUS)},
                "payments_available": plus.payments_available(),
            }
        )
