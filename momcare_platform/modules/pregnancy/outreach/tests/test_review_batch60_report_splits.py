"""Review batch 60: the NGO report's splits cannot be worked back out.

Failed before the fix: each split (applications by status and by source,
owned cases by outcome, cases by district) was protected one cell at a time
beside the exact total, so "accepted 7, closed 6, still open <5" meant one
case still open; and the impact report's share hid a small part but not a
small rest (7 of 9 = 77.8% gave 2).
"""

from __future__ import annotations

import pytest

from momcare_platform.core.ngo.tests.fixtures import make_app_mother, punjab
from momcare_platform.modules.pregnancy.bands import services as band_services
from momcare_platform.modules.pregnancy.emergencies import services as emergency_services
from momcare_platform.modules.pregnancy.outreach import impact
from momcare_platform.modules.pregnancy.outreach.tests.test_outreach import _activity

pytestmark = pytest.mark.django_db


def _sos(world, email):
    mother = make_app_mother(email, first_name="Zainab")
    case, _ = emergency_services.send_sos(
        mother,
        acknowledged=True,
        admin1=punjab(),
        admin2=world.lahore,
        country_code="PK",
        callback_phone="03331112222",
    )
    return case


def test_a_case_outcome_is_never_the_total_minus_the_rest(client, world):
    _activity(client, world, 6)  # six accepted and closed
    emergency_services.accept(_sos(world, "open@mother.test"), ngo_id=world.one.ngo.pk, by=world.one.admin)
    em = client.get("/api/ngo/reports/", **world.ngo_one()).json()["emergencies"]
    assert em["accepted"] == 7
    # Exact 6 closed beside 7 accepted gave the one still open.
    assert not isinstance(em["closed"], int) and not isinstance(em["still_open"], int)


def test_an_application_status_is_never_the_total_minus_the_rest(client, world):
    for n in range(6):
        mother = make_app_mother(f"app{n}@mother.test", first_name="Amina")
        application = band_services.submit_mother_application(
            mother, ngo=world.one.ngo, admin1=punjab(), admin2=world.lahore, country_code="PK", note="", consent=True
        )
        band_services.decide_application(application, approve=n < 5, note="Not covered", by=world.one.admin)
    apps = client.get("/api/ngo/reports/", **world.ngo_one()).json()["applications"]
    assert apps["received"] == 6
    assert not isinstance(apps["approved"], int) and not isinstance(apps["rejected"], int)


def test_a_share_hides_a_small_rest():
    assert impact.share(7, 9) is None
    assert impact.share(5, 10) == 50.0
    assert impact.share(9, 9) == 100.0
