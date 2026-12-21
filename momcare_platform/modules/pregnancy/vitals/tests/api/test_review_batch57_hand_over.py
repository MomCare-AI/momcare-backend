"""Review batch 57: a band window that began before the band was handed to her
is refused. Before, only windows that ENDED before the hand-over were; one
straddling it stored the previous wearer's seconds and BP on her record (a High
alert from a 172/115 that was never hers)."""

import random
from datetime import timedelta

import pytest

from momcare_platform.modules.pregnancy.vitals import simulator
from momcare_platform.modules.pregnancy.vitals.ingestion import ingest_windows, parse_batch
from momcare_platform.modules.pregnancy.vitals.models import Device, VitalReading
from momcare_platform.modules.pregnancy.vitals.tests.api.test_phase5_devices_staff import (  # noqa: F401
    hospital,
    worn_device,
)

pytestmark = pytest.mark.django_db


def test_a_window_begun_before_the_hand_over_is_refused(hospital):  # noqa: F811
    device, _patient = worn_device(hospital, ago=timedelta(minutes=2))
    device = Device.objects.select_related("assigned_pregnancy").get(pk=device.pk)
    assert device.assigned_at is not None
    start = device.assigned_at - timedelta(minutes=4)
    window = simulator.make_window(start, rng=random.Random(1))
    window["bp"] = [{"systolic": 172, "diastolic": 115, "measured_at": (start + timedelta(seconds=30)).isoformat()}]
    result = ingest_windows(device, parse_batch({"windows": [window]}))
    assert result[0]["status"] == "rejected"
    assert "before your pairing" in result[0]["reason"]
    assert not VitalReading.objects.filter(device=device).exists()


def test_a_window_begun_at_the_hand_over_is_kept(hospital):  # noqa: F811
    device, _patient = worn_device(hospital, ago=timedelta(minutes=6))
    device = Device.objects.select_related("assigned_pregnancy").get(pk=device.pk)
    assert device.assigned_at is not None
    window = simulator.make_window(device.assigned_at, rng=random.Random(2))
    result = ingest_windows(device, parse_batch({"windows": [window]}))
    assert result[0]["status"] == "created", result
