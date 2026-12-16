"""Review batch 42: the impact report's small cells cannot be worked back out.

Failed before the fix: a rating's mean was shown over 5+ answers even when the
survey's own results hide a count (5 answers, mean 4.8 = four 5s and one 4);
and screenings at home / at camps were protected one by one beside their exact
total, so a lone "<5" part was the total minus the other.
"""

from __future__ import annotations

import uuid

import pytest

from momcare_platform.modules.pregnancy.community.tests.conftest import register
from momcare_platform.modules.pregnancy.community.tests.test_phase22_camp_screening import (  # noqa: F401
    _item,
    _screen,
    _url,
    camp,
)
from momcare_platform.modules.pregnancy.outreach import impact
from momcare_platform.modules.pregnancy.outreach.models import Survey, SurveyResponse

pytestmark = pytest.mark.django_db


def test_no_mean_beside_a_hidden_rating_count(field):
    ngo = field.one.ngo
    survey = Survey.objects.create(
        ngo=ngo,
        title="Feedback",
        status=Survey.STATUS_OPEN,
        questions=[{"code": "q", "text": "How satisfied?", "type": "rating"}],
    )
    for n, value in enumerate([5, 5, 5, 5, 4]):
        SurveyResponse.objects.create(
            ngo=ngo,
            survey=survey,
            client_id=uuid.uuid4(),
            respondent_key=f"r{n}",
            channel=SurveyResponse.CHANNEL_CHOICES[0][0],
            answers={"q": value},
        )
    rating = impact.build_impact(ngo.pk)["surveys"]["results"][0]["ratings"][0]
    assert rating["mean_out_of_5"] is None


def test_a_camp_total_and_its_two_parts_never_show_one_part_alone(client, field, camp):  # noqa: F811
    # 6 screened: 5 walk-ins, 1 named woman. "5, <5" beside the total 6 gave 1.
    headers = field.ngo_admin()
    member_id = register(client, field.worker_auth())
    items = [_item(walk_in=True, systolic_bp=118, diastolic_bp=76) for _ in range(5)]
    items.append(_item(member=member_id, systolic_bp=118, diastolic_bp=76))
    assert _screen(client, headers, camp, items).status_code == 200
    summary = client.get(_url(camp, "summary/"), **headers).json()
    assert summary["screened"] == 6
    assert not isinstance(summary["walk_ins"], int) and not isinstance(summary["registered_women"], int)
