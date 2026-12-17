"""Review batch 62: a buffered window is not credited to firmware the band was
not running when it was recorded.

Failed before the fix: a status ping at 21:03 reported 2.3.0, then windows from
20:40 and 20:45 arrived with the app now saying 2.4.1 -- both were stored as made
by 2.4.1 and verified (2.4.1 being the validated firmware), and would have
counted as calibration evidence for it.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.modules.pregnancy.vitals.models import Device, VitalReading
from momcare_platform.modules.pregnancy.vitals.tests.api.test_phase5_my_device import STATUS, WINDOWS, pair, window
from momcare_platform.modules.pregnancy.vitals.tests.api.test_phase15_firmware import _post, _validated_model

pytestmark = pytest.mark.django_db


def test_windows_from_before_the_old_firmware_was_confirmed_are_not_the_new_firmwares(client, setup):
    Device.objects.filter(pk=setup.device.pk).update(model=_validated_model("2.4.1"))
    pair(client, setup)
    assert _post(client, STATUS, {"battery_pct": 80, "firmware": "2.3.0"}, setup.mine).status_code == 200
    now = timezone.now()
    buffered = [window(now - timedelta(minutes=25)), window(now - timedelta(minutes=20))]
    response = _post(client, WINDOWS, {"device": {"firmware": "2.4.1"}, "windows": buffered}, setup.mine)
    assert response.status_code == 201, response.content
    rows = list(VitalReading.objects.filter(device=setup.device).values_list("device_firmware", "unverified_device"))
    assert rows == [("", True), ("", True)]
