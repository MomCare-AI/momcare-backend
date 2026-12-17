"""Review batch 50: her Nutrition Score after the birth and on typed-only days.

* The gestational age it shows (and the week its anaemia line uses) stops at
  the birth: a score ten days after it read "42w…", trimester 3.
* A day of foods with no nutrient data has no score -- it used to read 0/100
  with every nutrient "below", and the weekly care plan took that as fact.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.clinical_tasks.tests.test_review_batch47_postnatal import give_birth
from momcare_platform.modules.pregnancy.nutrition import requirements as rq
from momcare_platform.modules.pregnancy.nutrition import services
from momcare_platform.modules.pregnancy.nutrition.scoring import score_day
from momcare_platform.modules.pregnancy.nutrition.tests.test_scoring import entry

pytestmark = pytest.mark.django_db


def test_the_scores_gestational_age_stops_at_the_birth(clinic):
    today = timezone.localdate()
    Pregnancy.objects.filter(pk=clinic.pregnancy.pk).update(edd=today - timedelta(days=10))
    give_birth(clinic, days_ago=20)
    pregnancy = Pregnancy.objects.select_related("birth_record", "patient").get(pk=clinic.pregnancy.pk)
    context = services.context_for(pregnancy, today)
    assert context["gestational_weeks"] == 38
    assert context["gestational_age"] == str(pregnancy.gestational_age)


def test_a_day_of_typed_foods_only_has_no_score():
    result = score_day([entry(), entry()], rq.requirements_for(age=28, conditions=()))
    assert result["score"] is None
    assert result["entries_without_nutrients"] == 2
    assert not any(c["in_score"] for c in result["components"])
