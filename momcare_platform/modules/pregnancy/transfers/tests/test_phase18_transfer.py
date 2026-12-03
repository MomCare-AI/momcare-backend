"""Phase 18 tables on a transfer (design 4.2): her birth record, babies,
screenings and their follow-ups move with her; the sender's printout stays;
the sender's frozen copy holds the birth but **never her screening answers**."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.modules.pregnancy.delivery.models import BirthRecord, Newborn
from momcare_platform.modules.pregnancy.mental_health import services as screening_services
from momcare_platform.modules.pregnancy.mental_health.models import MentalHealthScreening, ScreeningFollowUp
from momcare_platform.modules.pregnancy.reports import printouts
from momcare_platform.modules.pregnancy.reports.models import PatientPrintout
from momcare_platform.modules.pregnancy.transfers.models import TransferredPatientSnapshot

pytestmark = pytest.mark.django_db


@pytest.fixture
def phase18_rows(world):
    pregnancy = world.pregnancy
    birth = BirthRecord.objects.create(
        organization=world.sender.org,
        patient=world.patient,
        pregnancy=pregnancy,
        delivered_at=timezone.now() - timedelta(hours=20),
        place="this_facility",
        mode="caesarean_emergency",
        recorded_by=world.provider,
    )
    Newborn.objects.create(
        organization=world.sender.org,
        pregnancy=pregnancy,
        birth_record=birth,
        outcome="live_birth",
        birth_weight_g=2900,
    )
    screening, _ = screening_services.record_screening(
        pregnancy, instrument="phq9", answers=[2] * 6 + [0] * 3, mode="interview", by=world.provider
    )
    screening_services.record_follow_up(screening, outcome="contacted", note="Called her.", by=world.provider)
    printout = printouts.request_printout(pregnancy=pregnancy, kind="antenatal_card", by=world.provider)
    return {"birth": birth, "screening": screening, "printout": printout}


def test_her_birth_and_screenings_move_the_printout_stays_the_answers_are_not_copied(world, phase18_rows, completed):
    receiver = world.receiver.org.pk
    with bypass_rls():
        assert BirthRecord.objects.get().organization_id == receiver
        assert Newborn.objects.get().organization_id == receiver
        assert MentalHealthScreening.objects.get().organization_id == receiver
        assert ScreeningFollowUp.objects.get().organization_id == receiver
        assert PatientPrintout.objects.get().organization_id == world.sender.org.pk
        snapshot = TransferredPatientSnapshot.objects.get()
    data = snapshot.data
    assert data["births"][0]["mode"] == "caesarean_emergency"
    assert data["births"][0]["newborns"][0]["birth_weight_g"] == 2900
    assert "mental_health_screenings" not in data
    assert "screening" not in str(data).lower() and "Little interest" not in str(data)
