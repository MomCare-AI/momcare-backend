"""Review batch 54: camp leftovers are not counted as handed out; a field
distribution that happened before the item was retired is still recorded."""

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import punjab
from momcare_platform.modules.pregnancy.community.tests.conftest import cid, post, register, sync
from momcare_platform.modules.pregnancy.outreach.models import HealthCamp
from momcare_platform.modules.pregnancy.supplies.models import StockMovement

pytestmark = pytest.mark.django_db
S = "/api/ngo/supplies/"
IFA = {"name": "IFA", "category": "ifa_tablets", "unit": "tablet", "reorder_level": 10}


def test_camp_leftovers_are_not_counted_as_handed_out(client, field):
    h = field.ngo_admin()
    item = post(client, S, h, IFA).json()
    now = timezone.now()
    camp = HealthCamp.objects.create(
        ngo=field.one.ngo,
        title="C",
        starts_at=now - timedelta(hours=3),
        ends_at=now - timedelta(hours=1),
        admin1=punjab(),
        address="x",
        status=HealthCamp.STATUS_COMPLETED,
    )
    movements = f"{S}{item['id']}/movements/"
    assert post(client, movements, h, {"kind": "receive", "quantity": 500}).status_code == 201
    assert post(client, movements, h, {"kind": "to_camp", "quantity": 100, "camp": str(camp.pk)}).status_code == 201
    back = post(client, movements, h, {"kind": "adjust", "quantity": 30, "camp": str(camp.pk), "note": "leftovers"})
    assert back.status_code == 201 and back.json()["item"]["on_hand"] == 430
    report = client.get("/api/ngo/reports/impact/", **h).json()
    assert report["supplies"]["handed_out"][0]["quantity"] == 70


def _handed(item, when, member_id):
    return {
        "type": "distribution",
        "client_id": cid(),
        "supply_item": item["id"],
        "quantity": 30,
        "occurred_at": when.isoformat(),
        "member": member_id,
    }


def test_an_offline_distribution_before_the_retirement_is_kept(client, field):
    h = field.ngo_admin()
    item = post(client, S, h, IFA).json()
    post(client, f"{S}{item['id']}/movements/", h, {"kind": "receive", "quantity": 50})
    member_id = register(client, field.worker_auth())
    handed_at = timezone.now() - timedelta(days=1)
    assert post(client, f"{S}{item['id']}/retire/", h, {"reason": "new tender"}).status_code == 200
    result = sync(client, field.worker_auth(), [_handed(item, handed_at, member_id)]).json()["results"][0]
    assert result["status"] == "created", result
    assert StockMovement.objects.filter(kind=StockMovement.KIND_DISTRIBUTE, change=-30).count() == 1


def test_a_distribution_after_the_retirement_is_still_refused(client, field):
    h = field.ngo_admin()
    item = post(client, S, h, IFA).json()
    post(client, f"{S}{item['id']}/movements/", h, {"kind": "receive", "quantity": 50})
    member_id = register(client, field.worker_auth())
    assert post(client, f"{S}{item['id']}/retire/", h, {"reason": "new tender"}).status_code == 200
    later = timezone.now() + timedelta(minutes=1)
    result = sync(client, field.worker_auth(), [_handed(item, later, member_id)]).json()["results"][0]
    assert result["status"] == "rejected"
    assert not StockMovement.objects.filter(kind=StockMovement.KIND_DISTRIBUTE).exists()
