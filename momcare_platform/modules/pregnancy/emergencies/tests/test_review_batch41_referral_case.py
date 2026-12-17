"""Review batch 41: an NGO case from a referral re-checks the referral and her
consent under the lock her withdrawal takes, not on rows read earlier."""

from __future__ import annotations

import pytest
from django.utils import timezone

from momcare_platform.modules.pregnancy.community.models import CommunityMember, CommunityReferral
from momcare_platform.modules.pregnancy.emergencies import services
from momcare_platform.modules.pregnancy.emergencies.models import EmergencyCase
from momcare_platform.modules.pregnancy.emergencies.tests.test_phase22_tracking import _member_and_referral

pytestmark = pytest.mark.django_db


def _open(world, referral):
    return services.open_from_referral(referral, ngo_id=world.one.ngo.pk, by=world.one.admin)


def test_a_referral_cancelled_since_it_was_read_opens_no_case(world):
    _member, referral = _member_and_referral(world)
    CommunityReferral.objects.filter(pk=referral.pk).update(status=CommunityReferral.STATUS_CANCELLED)

    with pytest.raises(services.EmergencyError) as refused:
        _open(world, referral)  # the copy read before the cancellation
    assert refused.value.code == "referral_not_open"
    assert not EmergencyCase.objects.exists()


def test_a_woman_de_identified_since_she_was_read_opens_no_case(world):
    member, referral = _member_and_referral(world)
    CommunityMember.objects.filter(pk=member.pk).update(deidentified_at=timezone.now())

    with pytest.raises(services.EmergencyError) as refused:
        _open(world, referral)
    assert refused.value.code == "consent_withdrawn"
    assert not EmergencyCase.objects.exists()
