"""The 10 Dec 2026 validation audit, for the band and device serializers (the core rules
are tested in core/common/tests/test_validation_audit.py)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.common.validators import REASON_MAX
from momcare_platform.modules.pregnancy.bands.api.serializers import AllocateSerializer, LendSerializer
from momcare_platform.modules.pregnancy.vitals.api.serializers import (
    DeviceModelSerializer,
    DeviceSerializer,
    DeviceUpdateSerializer,
)

pytestmark = pytest.mark.django_db


def _errors(serializer_class, field, value):
    serializer = serializer_class(data={field: value}, partial=True, context={})
    try:
        serializer.is_valid()
    except KeyError:
        return None  # the whole-form check (which reads the request) means the field passed
    return serializer.errors.get(field)


@pytest.mark.parametrize("serializer_class", [AllocateSerializer, LendSerializer])
def test_a_band_cannot_be_due_back_in_the_past(serializer_class):
    last_week = (timezone.localdate() - timedelta(days=7)).isoformat()
    next_month = (timezone.localdate() + timedelta(days=30)).isoformat()
    assert "cannot be in the past" in str(_errors(serializer_class, "due_back_on", last_week))
    assert _errors(serializer_class, "due_back_on", next_month) is None


@pytest.mark.parametrize("serializer_class", [DeviceModelSerializer, DeviceSerializer, DeviceUpdateSerializer])
def test_device_notes_have_a_length_cap(serializer_class):
    assert f"{REASON_MAX} characters or fewer" in str(_errors(serializer_class, "notes", "a" * (REASON_MAX + 1)))
    assert f"{REASON_MAX} characters or fewer" not in str(_errors(serializer_class, "notes", "a" * REASON_MAX) or "")
