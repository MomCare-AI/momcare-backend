"""Review batch 52: a baby-movement time without its zone is refused, like
the contraction timer's (DRF read it as UTC)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.modules.pregnancy.companion.models import FetalMovementLog
from momcare_platform.modules.pregnancy.companion.tests.test_phase19_companion import MOVEMENTS, movement, post
from momcare_platform.modules.pregnancy.delivery.tests.conftest import at_weeks

pytestmark = pytest.mark.django_db


def test_a_movement_time_without_its_zone_is_refused(client, clinic):
    at_weeks(clinic.pregnancy, 30)
    naive = (timezone.now() - timedelta(minutes=40)).replace(tzinfo=None).isoformat()
    response = post(client, MOVEMENTS, clinic.mother_auth, movement("less_than_usual", started_at=naive))
    assert response.status_code == 400, response.content
    assert "started_at" in response.json()
    assert not FetalMovementLog.objects.exists()


def test_a_movement_time_with_its_offset_is_kept(client, clinic):
    at_weeks(clinic.pregnancy, 30)
    local = timezone.localtime(timezone.now() - timedelta(minutes=40), timezone.get_fixed_timezone(300))
    response = post(client, MOVEMENTS, clinic.mother_auth, movement(started_at=local.isoformat()))
    assert response.status_code == 201, response.content
