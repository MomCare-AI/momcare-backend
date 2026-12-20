"""Review batch 65: the companion's races.

* A movement entry arriving beside its own earlier copy (the replay lookup
  missed, the insert lost) with another answer is a conflict, never the stored
  "as usual" returned as a duplicate.
* Her birth-plan PUT locks her account row before reading her plan, so two
  first saves at once serialise instead of the second answering a 409.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.db import connection
from django.db.models.query import QuerySet
from django.test.utils import CaptureQueriesContext

from momcare_platform.core.users.models import User
from momcare_platform.modules.pregnancy.companion.models import BirthPlan, FetalMovementLog
from momcare_platform.modules.pregnancy.companion.tests.test_phase19_companion import (
    MOVEMENTS,
    PLAN,
    movement,
    plan_body,
    post,
)
from momcare_platform.modules.pregnancy.delivery.tests.conftest import at_weeks

pytestmark = pytest.mark.django_db


def test_a_changed_answer_that_lost_the_race_is_a_conflict(client, clinic):
    at_weeks(clinic.pregnancy, 30)
    body = movement("as_usual")
    assert post(client, MOVEMENTS, clinic.mother_auth, body).status_code == 201
    original_first = QuerySet.first
    missed = []

    def first(self):
        # The racing copy's replay lookup ran before the other one committed.
        if self.model is FetalMovementLog and not missed:
            missed.append(True)
            return None
        return original_first(self)

    with patch.object(QuerySet, "first", first):
        replay = post(client, MOVEMENTS, clinic.mother_auth, {**body, "pattern": "none"})
    assert missed
    assert replay.status_code == 409, replay.content
    assert replay.json()["code"] == "client_id_conflict"


def test_her_plan_save_locks_her_account_before_reading_her_plan(client, clinic):
    with CaptureQueriesContext(connection) as captured:
        response = client.put(PLAN, data=plan_body(), content_type="application/json", **clinic.mother_auth)
    assert response.status_code in (200, 201), response.content
    queries = [q["sql"] for q in captured.captured_queries]
    users, plans = f'"{User._meta.db_table}"', f'"{BirthPlan._meta.db_table}"'
    locked = next(i for i, sql in enumerate(queries) if users in sql and "FOR UPDATE" in sql)
    assert locked < next(i for i, sql in enumerate(queries) if plans in sql)
