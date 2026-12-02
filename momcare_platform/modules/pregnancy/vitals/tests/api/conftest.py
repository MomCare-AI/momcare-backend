"""Fixtures shared by the band tests (Phase 15 reuses Phase 5's)."""

import pytest
from django.conf import settings

from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceModel
from momcare_platform.modules.pregnancy.vitals.tests.api.test_phase5_devices_staff import (  # noqa: F401
    platform_admin,
)
from momcare_platform.modules.pregnancy.vitals.tests.api.test_phase5_my_device import (  # noqa: F401
    WINDOWS,
    pair,
    setup,
    starts,
    window,
)


@pytest.fixture
def cal(setup, client, make_staff, auth):  # noqa: F811 -- `setup` is the imported fixture
    """Her paired band (a catalogue model, firmware 2.4.1) with one stored
    window carrying BP 128/84 measured 60 s in and HR 82, and a provider and
    a nurse of her hospital."""
    model = DeviceModel.objects.create(manufacturer="Acme", model_name="Pulse 3")
    Device.objects.filter(pk=setup.device.pk).update(model=model)
    pair(client, setup)
    start = starts(1)[0]
    response = client.post(
        WINDOWS,
        data={"device": {"firmware": "2.4.1"}, "windows": [window(start, hr=82.0, bp=(128, 84))]},
        content_type="application/json",
        **setup.mine,
    )
    assert response.status_code == 201, response.content
    make_staff(setup.hospital.org, settings.ROLE_PROVIDER, "provider@band.test")
    make_staff(setup.hospital.org, settings.ROLE_NURSE, "nurse@band.test")
    setup.model = model
    setup.window_start = start
    setup.provider = auth("provider@band.test")
    setup.nurse = auth("nurse@band.test")
    return setup
