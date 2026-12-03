"""Phase 17 task/handover set-up on top of the Phase 8 ``clinic``: two branches
of hospital A, staff assigned to them (location-scoped roles see their own
branches), and the Phase 11 transfer fixtures for the transfer test."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.conf import settings

from momcare_platform.core.locations.models import Location
from momcare_platform.modules.pregnancy.transfers.tests.conftest import (  # noqa: F401 - Phase 11 fixtures
    completed,
    requested,
    world,
)


@pytest.fixture
def ward(clinic, make_staff, auth):
    main = clinic.location
    east = Location.objects.create(organization=clinic.a.org, name="East Wing")
    clinic.provider.locations.add(main)
    clinic.nurse.locations.add(main)
    east_nurse = make_staff(clinic.a.org, settings.ROLE_NURSE, "east-nurse@clinic.test")
    east_nurse.locations.add(east)
    care_manager = make_staff(clinic.a.org, settings.ROLE_CARE_MANAGER, "cm@clinic.test")
    care_manager.locations.add(main)
    clinic.other_provider.locations.add(clinic.other_patient.location)
    return SimpleNamespace(
        **vars(clinic),
        main=main,
        east=east,
        east_nurse=east_nurse,
        care_manager=care_manager,
        east_auth=auth(east_nurse.email),
        cm_auth=auth(care_manager.email),
    )
