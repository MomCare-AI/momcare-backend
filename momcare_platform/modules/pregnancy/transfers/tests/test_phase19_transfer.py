"""Phase 19 tables on a transfer (design 4.2): her movement log, contraction
sessions and birth plan move with her; a family grant has no organization and
is untouched (her family keeps following her at the new hospital)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.companion.models import BirthPlan, ContractionSession, FetalMovementLog
from momcare_platform.modules.pregnancy.family.models import FamilyAccessGrant

pytestmark = pytest.mark.django_db


@pytest.fixture
def phase19_rows(world):
    pregnancy, patient = world.pregnancy, world.patient
    now = timezone.now()
    FetalMovementLog.objects.create(
        organization=world.sender.org,
        patient=patient,
        pregnancy=pregnancy,
        started_at=now - timedelta(hours=2),
        pattern="as_usual",
        logged_by=patient.user,
    )
    ContractionSession.objects.create(
        organization=world.sender.org,
        patient=patient,
        pregnancy=pregnancy,
        started_at=now - timedelta(hours=1),
        ended_at=now - timedelta(minutes=50),
        contractions=[],
        logged_by=patient.user,
    )
    BirthPlan.objects.create(
        user=patient.user, organization=world.sender.org, patient=patient, pregnancy=pregnancy, companion_name="Ammi"
    )
    follower = User.objects.create_user(
        email="follower@family.test", password=None, role=Role.objects.get(code="family_member")
    )
    return FamilyAccessGrant.objects.create(
        patient_user=patient.user,
        family_user=follower,
        invite_email=follower.email,
        name="F",
        relation="Husband",
        scopes=["pregnancy_progress"],
        status="active",
    )


def test_her_companion_rows_move_and_her_family_grant_is_untouched(world, phase19_rows, completed):
    receiver = world.receiver.org.pk
    with bypass_rls():
        assert FetalMovementLog.objects.get().organization_id == receiver
        assert ContractionSession.objects.get().organization_id == receiver
        assert BirthPlan.objects.get().organization_id == receiver
        grant = FamilyAccessGrant.objects.get()
    assert grant.status == "active" and grant.pk == phase19_rows.pk


@pytest.fixture
def water_rows(world):
    from momcare_platform.modules.pregnancy.nutrition.models import HydrationEntry  # noqa: PLC0415

    return HydrationEntry.objects.create(
        organization=world.sender.org,
        patient=world.patient,
        pregnancy=world.pregnancy,
        log_date=timezone.localdate(),
        amount_ml=250,
        logged_by=world.patient.user,
    )


def test_her_water_log_moves_with_her(world, water_rows, completed):
    # 11 Dec 2026: her water log is her record (transfers._DENORMALISED).
    from momcare_platform.modules.pregnancy.nutrition.models import HydrationEntry  # noqa: PLC0415

    with bypass_rls():
        assert HydrationEntry.objects.get().organization_id == world.receiver.org.pk
