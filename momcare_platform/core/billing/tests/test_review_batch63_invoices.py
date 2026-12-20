"""Review batch 63: no invoice for a month before the hospital or its
subscription began; a stored trial end cannot be erased; a plan changed after
the draft is never priced silently; invoice numbers past 99999 keep counting."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from momcare_platform.core.billing import services
from momcare_platform.core.billing.models import Invoice, Plan
from momcare_platform.core.billing.tests.conftest import CONSOLE, last_month_start, post, put
from momcare_platform.core.organization.models import Organization

pytestmark = pytest.mark.django_db


def _subscribe(client, root, hospital, **body):
    url = f"{CONSOLE}/hospitals/{hospital.org.pk}/subscription/"
    return put(client, url, root, {"plan": "standard", "status": "active", **body})


def _draft(client, root, hospital):
    month = last_month_start().strftime("%Y-%m")
    return post(client, f"{CONSOLE}/invoices/", root, {"organization": str(hospital.org.pk), "month": month})


def test_a_month_before_the_hospital_existed_is_not_invoiced(client, root, plan, make_hospital):
    hospital = make_hospital("New Maternity")
    Organization.objects.filter(pk=hospital.org.pk).update(created_at=timezone.now())
    assert _subscribe(client, root, hospital).status_code == 200
    response = _draft(client, root, hospital)
    assert response.status_code == 409 and response.json()["code"] == "before_subscription"


def test_a_month_before_the_subscription_began_is_not_invoiced(client, root, plan, make_hospital):
    hospital = make_hospital("Later Maternity")
    assert _subscribe(client, root, hospital).status_code == 200
    draft = _draft(client, root, hospital).json()
    # The start is recorded after the draft: issue refuses it too.
    start = str(timezone.now().date())
    assert _subscribe(client, root, hospital, current_period_start=start).status_code == 200
    issued = post(client, f"{CONSOLE}/invoices/{draft['id']}/issue/", root)
    assert issued.status_code == 409 and issued.json()["code"] == "before_subscription"


def test_a_month_after_the_hospital_registered_is_still_invoiced(client, root, plan, make_hospital):
    hospital = make_hospital("Old Maternity")
    assert _subscribe(client, root, hospital).status_code == 200
    assert _draft(client, root, hospital).status_code == 201


def test_a_stored_trial_end_cannot_be_erased(client, root, plan, make_hospital):
    hospital = make_hospital("Trial Maternity")
    trial_end = str(timezone.now().date() + timedelta(days=5))
    assert _subscribe(client, root, hospital, status="trialing", trial_ends_on=trial_end).status_code == 200
    erased = _subscribe(client, root, hospital, trial_ends_on=None)
    assert erased.status_code == 400 and erased.json()["code"] == "trial_end_required"
    draft = _draft(client, root, hospital).json()
    issued = post(client, f"{CONSOLE}/invoices/{draft['id']}/issue/", root)
    assert issued.status_code == 409 and issued.json()["code"] == "in_trial"


def test_a_plan_changed_after_the_draft_is_not_priced_silently(client, root, plan, make_hospital):
    Plan.objects.create(code="premium", name="Premium", monthly_price=Decimal("90000.00"))
    hospital = make_hospital("Switch Maternity")
    assert _subscribe(client, root, hospital).status_code == 200
    draft = _draft(client, root, hospital).json()
    assert _subscribe(client, root, hospital, plan="premium").status_code == 200
    issued = post(client, f"{CONSOLE}/invoices/{draft['id']}/issue/", root)
    assert issued.status_code == 409 and issued.json()["code"] == "plan_changed"
    assert Invoice.objects.get(pk=draft["id"]).status == Invoice.STATUS_DRAFT


def test_the_invoice_number_counts_past_99999(make_hospital, plan):
    hospital = make_hospital("Count Maternity")
    year = timezone.now().year
    for number in (f"MC-{year}-99999", f"MC-{year}-100000"):
        Invoice.objects.create(
            organization=hospital.org,
            period_start=last_month_start(),
            period_end=last_month_start(),
            number=number,
            status=Invoice.STATUS_VOID,
        )
    assert services._next_number(year) == f"MC-{year}-100001"
