"""Review batch 55: a trial month is never invoiced, whatever the status is
now; frozen quantities are plain numbers (100, never "1E+2")."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from momcare_platform.core.billing import services
from momcare_platform.core.billing.models import Plan
from momcare_platform.core.billing.tests.conftest import CONSOLE, last_month_start, post, put

pytestmark = pytest.mark.django_db


def test_frozen_quantities_are_plain_numbers():
    plan = Plan(
        code="x",
        name="X",
        monthly_price=Decimal("10"),
        included={"readings": 100},
        unit_prices={"readings": "1", "staff_seats": "2"},
    )
    lines, _ = services.price_lines(plan, {"readings": 300, "staff_seats": 20})
    by_code = {line["code"]: line for line in lines}
    assert by_code["readings"]["quantity"] == "200"
    assert by_code["readings"]["included"] == "100"
    assert by_code["staff_seats"]["used"] == "20"


def test_a_trial_month_is_not_invoiced_after_the_status_changes(client, root, plan, make_hospital):
    hospital = make_hospital("Flip Maternity")
    url = f"{CONSOLE}/hospitals/{hospital.org.pk}/subscription/"
    trial_end = str(timezone.now().date() + timedelta(days=5))
    assert (
        put(client, url, root, {"plan": "standard", "status": "trialing", "trial_ends_on": trial_end}).status_code
        == 200
    )
    assert put(client, url, root, {"plan": "standard", "status": "active"}).status_code == 200
    month = last_month_start().strftime("%Y-%m")
    draft = post(client, f"{CONSOLE}/invoices/", root, {"organization": str(hospital.org.pk), "month": month}).json()
    issued = post(client, f"{CONSOLE}/invoices/{draft['id']}/issue/", root)
    assert issued.status_code == 409 and issued.json()["code"] == "in_trial"
