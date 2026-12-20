"""Review batch 58: a declined NGO cannot win the case, and an SOS long after an
unanswered request reaches people again."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.conf import settings
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import district, sindh
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.emergencies import services
from momcare_platform.modules.pregnancy.emergencies.models import EmergencyAccessGrant, EmergencyCase
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import sos

pytestmark = pytest.mark.django_db


def test_a_decline_committed_meanwhile_stops_the_accept(world, monkeypatch):
    """Coordinator A read the offer (not declined); coordinator B of the same
    NGO declined; then A's accept runs."""
    case, _ = services.send_sos(world.unenrolled, acknowledged=True)
    ngo = world.one.ngo.pk
    stale = services.offer_for(case.pk, ngo)
    services.decline(case, ngo_id=ngo, by=world.one.admin, reason="no vehicle")
    services.decline(case, ngo_id=world.two.ngo.pk, by=world.two.admin, reason="no vehicle")
    monkeypatch.setattr(services, "offer_for", lambda c, n: stale)
    with pytest.raises(services.EmergencyError) as refused:
        services.accept(case, ngo_id=ngo, by=world.one.admin)
    assert refused.value.code == "not_offered"
    case.refresh_from_db()
    assert case.status == "requested" and case.owner_ngo_id is None
    assert not EmergencyAccessGrant.objects.filter(case=case).exists()


def _alert_and_case(client, world, body):
    first = sos(client, world.enrolled_auth(), **body)
    assert first.status_code == 201, first.content
    return first.json()["case"]["id"]


@pytest.fixture
def nobody_covers(world):
    world.far.ngo.service_areas.update(is_active=False)
    return dict(admin1=sindh().pk, admin2=district("Karachi", sindh()).pk, country_code="PK")


def test_an_sos_long_after_an_unanswered_request_is_a_new_case(client, world, nobody_covers):
    case_id = _alert_and_case(client, world, nobody_covers)
    Alert.objects.filter(pregnancy__patient=world.patient, source=Alert.SOURCE_SOS).update(status="resolved")
    hours = settings.MOMCARE_EMERGENCY_GRANT_MAX_HOURS + 1
    EmergencyCase.objects.filter(pk=case_id).update(requested_at=timezone.now() - timedelta(hours=hours))

    second = sos(client, world.enrolled_auth(), **nobody_covers)
    assert second.status_code == 201 and second.json()["created"] is True
    assert second.json()["case"]["id"] != case_id
    assert EmergencyCase.objects.get(pk=case_id).status == "cancelled"
    assert Alert.objects.filter(
        pregnancy__patient=world.patient, source=Alert.SOURCE_SOS, status__in=Alert.LIVE_STATUSES
    ).exists()


def test_a_second_press_soon_after_still_joins_the_open_request(client, world, nobody_covers):
    case_id = _alert_and_case(client, world, nobody_covers)
    second = sos(client, world.enrolled_auth(), **nobody_covers)
    assert second.status_code == 200 and second.json()["created"] is False
    assert second.json()["case"]["id"] == case_id
