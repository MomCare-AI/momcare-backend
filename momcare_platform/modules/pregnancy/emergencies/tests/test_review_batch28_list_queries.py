"""Review batch 28: the emergency case lists read each lookup once per page.

Failed before the fix: every case on a page ran its own queries (her contact,
the NGO's name, the vehicle, the offer count, the latest fix, the NGO's grant):
a hospital page of 20 cases ran over 200 queries.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.modules.pregnancy.emergencies.models import (
    AmbulancePosition,
    EmergencyAccessGrant,
    EmergencyCase,
    EmergencyContact,
    EmergencyOffer,
)

pytestmark = pytest.mark.django_db


def _cases(world, n, *, grant=True):
    made = []
    for _ in range(n):
        case = EmergencyCase.objects.create(
            source=EmergencyCase.SOURCE_SOS,
            severity="critical",
            location_consent_basis=EmergencyCase.CONSENT_SOS_PRESS,
            organization=world.hospital.org,
            owner_ngo=world.one.ngo,
            ambulance=world.ambulance,
            status=EmergencyCase.STATUS_DISPATCHED,
        )
        EmergencyContact.objects.create(case=case, latitude=31.5, longitude=74.3, callback_phone="03001234567")
        EmergencyOffer.objects.create(case=case, ngo=world.one.ngo)
        AmbulancePosition.objects.create(
            ngo=world.one.ngo,
            ambulance=world.ambulance,
            case=case,
            latitude=31.52,
            longitude=74.35,
            recorded_at=timezone.now(),
        )
        if grant:
            EmergencyAccessGrant.objects.create(
                case=case, ngo=world.one.ngo, expires_at=timezone.now() + timedelta(hours=2)
            )
        made.append(case)
    return made


def _selects(client, url, headers):
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(url, **headers)
    assert response.status_code == 200, response.content
    return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT")), response.json()


@pytest.mark.parametrize(
    ("who", "url"), [("hospital_admin", "/api/emergencies/"), ("ngo_one", "/api/ngo/emergencies/")]
)
def test_the_case_list_query_count_does_not_grow_with_rows(client, world, who, url):
    headers = getattr(world, who)()
    _cases(world, 2)
    small, _ = _selects(client, url, headers)
    _cases(world, 6)
    large, body = _selects(client, url, headers)
    assert body["count"] == 8
    assert large <= small


@pytest.mark.parametrize(
    ("who", "base"), [("hospital_admin", "/api/emergencies/"), ("ngo_one", "/api/ngo/emergencies/")]
)
def test_a_list_row_says_what_its_detail_says(client, world, who, base):
    headers = getattr(world, who)()
    with_grant = _cases(world, 1)[0]
    without = _cases(world, 1, grant=False)[0]
    rows = {row["id"]: row for row in client.get(base, **headers).json()["results"]}
    for case in (with_grant, without):
        detail = client.get(f"{base}{case.pk}/", **headers).json()
        row = rows[str(case.pk)]
        for key in ("location", "callback_phone", "ambulance", "access", "responder", "offered_to_ngos"):
            assert row.get(key) == detail.get(key), key
        assert (row["eta"] or {}).get("status") == (detail["eta"] or {}).get("status")
    if who == "ngo_one":  # no grant, no location: the page read keeps the rule
        assert rows[str(without.pk)]["location"] is None and rows[str(without.pk)]["callback_phone"] is None
        assert rows[str(with_grant.pk)]["location"] is not None
