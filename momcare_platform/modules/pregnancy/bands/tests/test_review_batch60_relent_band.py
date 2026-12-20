"""Review batch 60: a re-lent band is not judged by its previous holder's syncs.

Failed before the fix: ``last_seen_at`` and ``battery_pct`` stay on the band
through return and restock, and the offline rule took ``last_seen_at`` before
the loan's start, so a band lent minutes ago read "offline" at its old 5 %
battery and the sweep sent a coordinator after it; the previous holder's
low-battery notices counted towards the new loan's "repeatedly low" task.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.ngo.tests.fixtures import make_ngo
from momcare_platform.modules.pregnancy.bands import services
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceEvent

pytestmark = pytest.mark.django_db


@pytest.fixture
def relent(make_hospital):
    made = make_ngo(band_code="RL")
    first, second = make_hospital("First Hospital"), make_hospital("Second Hospital")
    band = services.add_bands(made.ngo, batch="T", by=made.admin, quantity=1)[0]
    services.lend_to_hospital(band, organization_id=first.org.pk, by=made.admin, subsidy_level="standard")
    Device.objects.filter(pk=band.pk).update(last_seen_at=timezone.now() - timedelta(days=10), battery_pct=5)
    for _ in range(3):
        DeviceEvent.objects.create(organization=first.org, device=band, event_type=DeviceEvent.TYPE_LOW_BATTERY)
    services.mark_returned(band, by=made.admin)
    services.restock(band, by=made.admin)
    services.lend_to_hospital(band, organization_id=second.org.pk, by=made.admin, subsidy_level="standard")
    band.refresh_from_db()
    return band


def test_a_band_lent_minutes_ago_is_not_offline_or_low(relent):
    assert services.live_status(relent, services.open_loan(relent)) == Device.NGO_DEPLOYED


def test_the_sweep_opens_no_task_for_the_previous_holder(relent):
    with bypass_rls():
        created = services.generate_tasks()
    assert created["band_offline"] == 0 and created["low_battery_repeated"] == 0


def test_a_re_lent_band_that_never_syncs_is_offline_from_its_loan(relent):
    later = timezone.now() + timedelta(hours=5)
    assert services.live_status(relent, services.open_loan(relent), now=later) == "offline"
    with bypass_rls():
        assert services.generate_tasks(now=later)["band_offline"] == 1


def test_a_generated_serial_never_differs_from_a_taken_one_only_by_case(make_hospital):
    made = make_ngo(band_code="CS")
    hospital = make_hospital("Lower Case Hospital")
    with bypass_rls():
        Device.objects.create(organization=hospital.org, serial_number="mcb-cs-0001")
    band = services.add_bands(made.ngo, batch="T", by=made.admin, quantity=1)[0]
    assert band.serial_number == "MCB-CS-0002"
