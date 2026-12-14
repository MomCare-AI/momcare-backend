"""Review batch 29: the NGO band and application lists read consent once per page.

The count tests failed before the fix: every row checked her band-programme
consent on its own (the band list does this for the whole inventory, since its
display status is derived). The rest prove the page read keeps the D22 rule.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import PASSWORD, make_app_mother, make_ngo, punjab
from momcare_platform.core.patients.consents import granted_users, has_consent, record_consent
from momcare_platform.modules.pregnancy.bands import services

pytestmark = pytest.mark.django_db
PURPOSE = "ngo_band_programme"


def _mothers(made, n, tag):
    services.add_bands(made.ngo, batch=f"B{tag}", by=made.admin, quantity=n)
    made_now = []
    for i in range(n):
        mother = make_app_mother(f"m{tag}{i}@app.test", first_name=f"Mother{tag}{i}")
        application = services.submit_mother_application(
            mother, ngo=made.ngo, admin1=punjab(), admin2=None, country_code="PK", note="x", consent=True
        )
        application = services.decide_application(application, approve=True, note="", by=made.admin)
        services.allocate(application, by=made.admin, subsidy_level="full")
        made_now.append(mother)
    return made_now


def _selects(client, url, headers):
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(url, **headers)
    assert response.status_code == 200, response.content
    return sum(1 for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT")), response.json()


@pytest.mark.parametrize("url", ["/api/ngo/band-applications/", "/api/ngo/bands/"])
def test_the_list_query_count_does_not_grow_with_rows(client, auth, url):
    made = make_ngo(band_code="HF")
    headers = auth(made.admin.email, PASSWORD)
    _mothers(made, 2, "a")
    small, _ = _selects(client, url, headers)
    _mothers(made, 5, "b")
    large, body = _selects(client, url, headers)
    assert body["count"] == 7
    assert large <= small


def test_a_withdrawal_still_hides_her_name_on_both_lists(client, auth):
    made = make_ngo(band_code="HF")
    headers = auth(made.admin.email, PASSWORD)
    keeps, withdraws = _mothers(made, 2, "w")
    record_consent(purpose=PURPOSE, status="withdrawn", recorded_by=withdraws, recorded_via="app", user=withdraws)

    apps = client.get("/api/ngo/band-applications/", **headers).json()["results"]
    names = {a["applicant_name"] for a in apps}
    assert keeps.get_full_name() in names and withdraws.get_full_name() not in names
    bands = client.get("/api/ngo/bands/", **headers).json()["results"]
    holders = {b["holder_name"] for b in bands}
    assert keeps.get_full_name() in holders and withdraws.get_full_name() not in holders
    # Each row says what its detail says.
    for band in bands:
        detail = client.get(f"/api/ngo/bands/{band['id']}/", **headers).json()
        assert (band["holder_name"], band["loan"]) == (detail["holder_name"], detail["loan"])


def test_granted_users_agrees_with_has_consent(make_hospital):
    from momcare_platform.core.patients.services import onboard_patient  # noqa: PLC0415

    granted, withdrawn, regranted, never = (make_app_mother(f"g{i}@app.test") for i in range(4))
    for woman in (granted, withdrawn, regranted):
        record_consent(purpose=PURPOSE, status="granted", recorded_by=woman, recorded_via="app", user=woman)
    record_consent(purpose=PURPOSE, status="withdrawn", recorded_by=withdrawn, recorded_via="app", user=withdrawn)
    # A newer answer on her linked clinical record wins over her account's.
    hospital = make_hospital("Consent Hospital")
    patient = onboard_patient(
        organization=hospital.org,
        patient_data={"first_name": "Re", "last_name": "Granted", "user": regranted},
        pregnancy_data={"lmp": timezone.localdate() - timedelta(weeks=20)},
    )
    record_consent(
        purpose=PURPOSE, status="withdrawn", recorded_by=hospital.admin, recorded_via="staff", patient=patient
    )

    women = [granted, withdrawn, regranted, never]
    expected = {w.pk for w in women if has_consent(w, PURPOSE)}
    assert granted_users([w.pk for w in women], PURPOSE) == expected == {granted.pk}
