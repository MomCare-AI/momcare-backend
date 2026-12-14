"""Review batch 30: the NGO beneficiary list reads consent and bands once per page.

The count test failed before the fix: every row checked her band-programme
consent and looked up the band she holds on its own. The control proves the
page read keeps the D22 rule (a withdrawal hides her name, area and band).
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from momcare_platform.core.ngo.tests.fixtures import PASSWORD, make_app_mother, make_ngo, punjab
from momcare_platform.core.patients.consents import record_consent
from momcare_platform.modules.pregnancy.bands import services as band_services
from momcare_platform.modules.pregnancy.outreach import services
from momcare_platform.modules.pregnancy.outreach.models import Beneficiary, Programme

pytestmark = pytest.mark.django_db
URL = "/api/ngo/beneficiaries/"


def _programme(made):
    return Programme.objects.create(ngo=made.ngo, name="Bands for mothers", starts_on="2026-01-01")


def _enrol(made, programme, n, tag):
    band_services.add_bands(made.ngo, batch=f"B{tag}", by=made.admin, quantity=n)
    mothers = []
    for i in range(n):
        mother = make_app_mother(f"b{tag}{i}@app.test", first_name=f"Ben{tag}{i}")
        application = band_services.submit_mother_application(
            mother, ngo=made.ngo, admin1=punjab(), admin2=None, country_code="PK", note="x", consent=True
        )
        application = band_services.decide_application(application, approve=True, note="", by=made.admin)
        band_services.allocate(application, by=made.admin, subsidy_level="full")
        services.enrol(programme, application, by=made.admin, eligibility=Beneficiary.ELIGIBLE, notes="")
        mothers.append(mother)
    return mothers


def _selects(client, headers):
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(URL, **headers)
    assert response.status_code == 200, response.content
    return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT")), response.json()


def test_the_list_query_count_does_not_grow_with_rows(client, auth):
    made = make_ngo(band_code="HF")
    headers = auth(made.admin.email, PASSWORD)
    programme = _programme(made)
    _enrol(made, programme, 2, "a")
    small, _ = _selects(client, headers)
    _enrol(made, programme, 5, "b")
    large, body = _selects(client, headers)
    assert body["count"] == 7
    assert large <= small, (small, large)


def test_a_withdrawal_still_hides_her_name_area_and_band(client, auth):
    made = make_ngo(band_code="HF")
    headers = auth(made.admin.email, PASSWORD)
    keeps, withdraws = _enrol(made, _programme(made), 2, "w")
    record_consent(
        purpose="ngo_band_programme", status="withdrawn", recorded_by=withdraws, recorded_via="app", user=withdraws
    )

    rows = client.get(URL, **headers).json()["results"]
    shown = {r["name"]: r for r in rows if r["consent_active"]}
    hidden = [r for r in rows if not r["consent_active"]]
    assert set(shown) == {keeps.get_full_name()}
    assert shown[keeps.get_full_name()]["band_serial"]
    assert len(hidden) == 1 and (hidden[0]["name"], hidden[0]["area"], hidden[0]["band_serial"]) == (None, None, None)
    # Each row says what its detail says.
    for row in rows:
        assert client.get(f"{URL}{row['id']}/", **headers).json() == row
