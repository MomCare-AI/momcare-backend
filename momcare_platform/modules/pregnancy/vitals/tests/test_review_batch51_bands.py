"""Review batch 51: a band's upload and notices under its row lock.

* An upload whose band was taken off her meanwhile (the request read it while
  paired) stores nothing on the old pregnancy.
* A sweep that read a band as silent opens no second offline notice when one
  was opened meanwhile (the cron and the beat ran together).
"""

from __future__ import annotations

import random
from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.modules.pregnancy.vitals import devices, simulator
from momcare_platform.modules.pregnancy.vitals.ingestion import ingest_windows, parse_batch
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceEvent, VitalReading
from momcare_platform.modules.pregnancy.vitals.tests.api.test_phase5_devices_staff import (  # noqa: F401 - fixture
    hospital,
    worn_device,
)

pytestmark = pytest.mark.django_db


def test_an_upload_racing_an_unpairing_stores_nothing(hospital):  # noqa: F811
    device, _ = worn_device(hospital)
    stale = Device.objects.select_related("assigned_pregnancy").get(pk=device.pk)
    Device.objects.filter(pk=device.pk).update(paired_at=None)  # the unpairing, committed meanwhile
    window = simulator.make_window(timezone.now() - timedelta(minutes=10), rng=random.Random(2))
    results = ingest_windows(stale, parse_batch({"windows": [window]}))
    assert [r["status"] for r in results] == ["rejected"]
    assert not VitalReading.objects.filter(device=device).exists()


def test_a_stale_sweep_opens_no_second_offline_notice(hospital):  # noqa: F811
    device, _ = worn_device(hospital, ago=timedelta(hours=6))
    stale = Device.objects.select_related("assigned_pregnancy__patient").get(pk=device.pk)
    assert devices._open_offline_notice(stale) is True
    assert devices._open_offline_notice(stale) is False
    assert DeviceEvent.objects.filter(device=device, event_type=DeviceEvent.TYPE_OFFLINE).count() == 1
