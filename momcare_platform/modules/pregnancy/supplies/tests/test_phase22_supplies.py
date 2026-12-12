"""Supplies inventory beyond bands (Phase 22, design N3): items, the
append-only ledger, stock on hand derived from it, low stock, distributions
from the portal and the field app, the low-stock task."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import CLINICAL_KEYS, keys_in
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.bands import services as band_services
from momcare_platform.modules.pregnancy.bands.models import NgoTask
from momcare_platform.modules.pregnancy.community.tests.conftest import (
    CONSENT,
    cid,
    patch,
    post,
    register,
    sync,
    visit_item,
)
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import count_as, probe_role
from momcare_platform.modules.pregnancy.supplies.models import StockMovement, SupplyItem

pytestmark = pytest.mark.django_db

SUPPLIES = "/api/ngo/supplies/"
IFA_NAME = "Iron-folic acid 60 mg + 400 mcg"
IFA: dict[str, object] = {"name": IFA_NAME, "category": "ifa_tablets", "unit": "tablet", "reorder_level": 100}


def _item(client, headers, **overrides) -> dict:
    response = post(client, SUPPLIES, headers, {**IFA, **overrides})
    assert response.status_code == 201, response.content
    return response.json()


def _move(client, headers, item_id, **body):
    return post(client, f"{SUPPLIES}{item_id}/movements/", headers, body)


def test_stock_on_hand_is_the_ledgers_sum_and_low_stock_is_derived(client, field):
    headers = field.coordinator_auth()
    item = _item(client, headers)
    assert item["on_hand"] == 0 and item["low_stock"] is True  # nothing yet: at or below 100
    received = _move(client, headers, item["id"], kind="receive", quantity=500, batch_number="B-12")
    assert received.status_code == 201, received.content
    assert received.json()["item"]["on_hand"] == 500 and received.json()["item"]["low_stock"] is False
    member_id = register(client, field.worker_auth())
    given = _move(client, headers, item["id"], kind="distribute", quantity=90, member=member_id)
    assert given.status_code == 201
    assert given.json()["movement"]["change"] == -90 and given.json()["movement"]["member"]["id"] == member_id
    _move(client, headers, item["id"], kind="expire", quantity=300, note="Batch B-12 expired")
    adjusted = _move(client, headers, item["id"], kind="adjust", quantity=-15, note="Count on 4 Dec")
    assert adjusted.json()["item"]["on_hand"] == 95 and adjusted.json()["item"]["low_stock"] is True
    low = client.get(f"{SUPPLIES}low-stock/", **headers).json()
    assert [row["id"] for row in low["results"]] == [item["id"]]
    ledger = client.get(f"{SUPPLIES}{item['id']}/movements/", **headers).json()
    assert ledger["count"] == 4 and sum(row["change"] for row in ledger["results"]) == 95
    assert keys_in(ledger) & CLINICAL_KEYS == set()


def test_the_portal_never_goes_below_zero_and_each_kind_keeps_its_sign(client, field):
    headers = field.ngo_admin()
    item = _item(client, headers, reorder_level=0)
    _move(client, headers, item["id"], kind="receive", quantity=10)
    short = _move(client, headers, item["id"], kind="distribute", quantity=11)
    assert short.status_code == 409 and short.json()["code"] == "insufficient_stock" and short.json()["on_hand"] == 10
    assert _move(client, headers, item["id"], kind="receive", quantity=0).status_code == 400
    assert _move(client, headers, item["id"], kind="receive", quantity=-5).status_code == 400
    assert _move(client, headers, item["id"], kind="adjust", quantity=0, note="x").status_code == 400
    no_note = _move(client, headers, item["id"], kind="adjust", quantity=3)
    assert no_note.status_code == 400 and "note" in no_note.json()
    no_camp = _move(client, headers, item["id"], kind="to_camp", quantity=2)
    assert no_camp.status_code == 400 and no_camp.json()["code"] == "camp_required"
    # A woman is named only on a distribution, and only with her consent.
    member_id = register(client, field.worker_auth())
    named = _move(client, headers, item["id"], kind="expire", quantity=1, member=member_id)
    assert named.status_code == 400 and named.json()["code"] == "member_not_allowed"
    post(
        client,
        f"/api/ngo/community-members/{member_id}/consent/",
        headers,
        {"purpose": "community_outreach", "status": "withdrawn", "method": "verbal", "text_version": "2026-12-04"},
    )
    withdrawn = _move(client, headers, item["id"], kind="distribute", quantity=1, member=member_id)
    assert withdrawn.status_code == 409 and withdrawn.json()["code"] == "consent_withdrawn"
    assert StockMovement.objects.filter(item_id=item["id"]).count() == 1


def test_items_are_unique_while_active_and_retired_items_keep_their_ledger(client, field):
    headers = field.ngo_admin()
    item = _item(client, headers)
    clash = post(client, SUPPLIES, headers, {**IFA, "name": IFA_NAME.upper()})
    assert clash.status_code == 409 and clash.json()["code"] == "duplicate_name"
    _move(client, headers, item["id"], kind="receive", quantity=20)
    assert post(client, f"{SUPPLIES}{item['id']}/retire/", headers).status_code == 400  # a reason
    retired = post(client, f"{SUPPLIES}{item['id']}/retire/", headers, {"reason": "Replaced by the 2027 tender"})
    assert retired.status_code == 200 and retired.json()["is_active"] is False and retired.json()["on_hand"] == 20
    assert _move(client, headers, item["id"], kind="receive", quantity=5).status_code == 409
    renamed = patch(client, f"{SUPPLIES}{item['id']}/", headers, {"reorder_level": 5})
    assert renamed.status_code == 409
    assert _item(client, headers)["name"] == IFA["name"]  # the name is free again


def test_another_ngo_and_other_roles_never_reach_the_stock(client, field):
    item = _item(client, field.ngo_admin())
    assert client.get(f"{SUPPLIES}{item['id']}/", **field.ngo_two_admin()).status_code == 404
    assert _move(client, field.ngo_two_admin(), item["id"], kind="receive", quantity=1).status_code == 404
    assert client.get(SUPPLIES, **field.ngo_two_admin()).json()["count"] == 0
    for headers in (field.worker_auth(), field.hospital_admin(), field.mother_auth()):
        assert client.get(SUPPLIES, **headers).status_code == 403
    # Another NGO's woman or camp is not found.
    far_member = register(client, field.far_worker_auth())
    _move(client, field.ngo_admin(), item["id"], kind="receive", quantity=5)
    response = _move(client, field.ngo_admin(), item["id"], kind="distribute", quantity=1, member=far_member)
    assert response.status_code == 400 and "member" in response.json()


def test_the_field_app_records_distributions_offline(client, field):
    item = _item(client, field.ngo_admin())
    headers = field.worker_auth()
    member = {
        "type": "member",
        "client_id": cid(),
        "name": "Shazia Bibi",
        "phone": "03211234567",
        "admin1": None,
        "village": "Chak 12",
        "age_years": 24,
        "consent": dict(CONSENT),
    }
    from momcare_platform.core.ngo.tests.fixtures import punjab  # noqa: PLC0415

    member["admin1"] = punjab().pk
    visit = visit_item(member_client_id=member["client_id"])
    handed = {
        "type": "distribution",
        "client_id": cid(),
        "supply_item": item["id"],
        "quantity": 30,
        "occurred_at": (timezone.now() - timedelta(hours=2)).isoformat(),
        "visit_client_id": visit["client_id"],
        "note": "One month's tablets",
    }
    result = sync(client, headers, [member, visit, handed]).json()
    assert [r["status"] for r in result["results"]] == ["created", "created", "created"]
    # Handed out offline with nothing recorded as received: kept, never lost;
    # the negative balance is for a coordinator to reconcile.
    assert result["results"][2]["data"] == {"item": IFA["name"], "quantity": 30, "unit": "tablet", "on_hand": -30}
    movement = StockMovement.objects.get()
    assert movement.kind == "distribute" and movement.recorded_via == "field_app"
    assert movement.member is not None and movement.member.client_id is not None
    assert movement.home_visit is not None
    replay = sync(client, headers, [handed]).json()
    assert replay["results"][0]["status"] == "duplicate" and StockMovement.objects.count() == 1
    # A woman the worker does not work, or no subject at all, is refused.
    other = register(client, field.other_worker_auth())
    refused = sync(
        client,
        headers,
        [
            {**handed, "client_id": cid(), "visit_client_id": None, "member": other},
            {**handed, "client_id": cid(), "visit_client_id": None},
            {**handed, "client_id": cid(), "supply_item": cid()},
        ],
    ).json()
    assert [r["status"] for r in refused["results"]] == ["rejected"] * 3


def test_the_sweep_opens_one_low_stock_task_and_closes_it_once_restocked(client, field):
    headers = field.ngo_admin()
    item = _item(client, headers, reorder_level=50)
    _move(client, headers, item["id"], kind="receive", quantity=40)
    assert band_services.generate_tasks()[NgoTask.TYPE_LOW_STOCK] == 1
    assert band_services.generate_tasks()[NgoTask.TYPE_LOW_STOCK] == 0
    task = NgoTask.objects.get(supply_item_id=item["id"])
    assert task.ngo_id == field.one.ngo.pk and "40 tablet(s) left" in task.title
    listed = client.get("/api/ngo/tasks/?type=low_stock", **headers).json()["results"][0]
    assert listed["subject"] == "supply_item" and listed["supply_item"]["name"] == IFA["name"]
    assert listed["band_id"] is None and listed["community_member"] is None
    assert Notification.objects.filter(notification_type="low_stock", ngo=field.one.ngo).exists()
    _move(client, headers, item["id"], kind="receive", quantity=500)
    assert band_services.generate_tasks()["closed_restocked"] == 1
    task.refresh_from_db()
    assert task.status == "done"


def test_the_ledger_is_append_only_even_through_the_bypass(client, field):
    item = _item(client, field.ngo_admin())
    _move(client, field.ngo_admin(), item["id"], kind="receive", quantity=5)
    import psycopg  # noqa: PLC0415

    for statement in ("UPDATE supplies_stockmovement SET change = 500", "DELETE FROM supplies_stockmovement"):
        with connection.cursor() as cursor:
            cursor.execute("SAVEPOINT guard")
            cursor.execute("SELECT set_config('app.rls_bypass', 'on', true)")
            with pytest.raises(Exception) as refused:  # noqa: PT011 - the driver's own error class
                cursor.execute(statement)
            cursor.execute("ROLLBACK TO SAVEPOINT guard")
        assert isinstance(refused.value.__cause__, psycopg.errors.InsufficientPrivilege)


def test_rls_supplies_are_their_ngos_only(client, field):
    for headers in (field.ngo_admin(), field.ngo_two_admin()):
        item = _item(client, headers)
        _move(client, headers, item["id"], kind="receive", quantity=5)
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        for table in ("supplies_supplyitem", "supplies_stockmovement"):
            seen = (
                count_as(cursor, role, table, ngo=field.one.ngo.pk),
                count_as(cursor, role, table, ngo=field.one.ngo.pk, where=f"WHERE ngo_id = '{field.two.ngo.pk}'"),
                count_as(cursor, role, table, org=field.hospital.org.pk),
                count_as(cursor, role, table),
            )
            assert seen == (1, 0, 0, 0), table


def test_her_app_shows_what_the_ngo_handed_her(client, field):
    headers = field.worker_auth()
    member_id = register(client, headers)
    code = post(client, f"/api/ngo/field/members/{member_id}/link-code/", headers).json()["code"]
    assert post(client, "/api/my-community/link/", field.mother_auth(), {"code": code}).status_code == 201
    item = _item(client, field.ngo_admin())
    _move(client, field.ngo_admin(), item["id"], kind="receive", quantity=100)
    _move(client, field.ngo_admin(), item["id"], kind="distribute", quantity=30, member=member_id)
    record = client.get("/api/my-community/", **field.mother_auth()).json()["results"][0]
    assert record["supplies_received"][0]["item"] == IFA["name"] and record["supplies_received"][0]["quantity"] == 30
    assert "not a prescription" in record["supplies_received"][0]["note"]


def test_list_query_counts_are_fixed(client, field):
    headers = field.ngo_admin()

    def count(url):
        with CaptureQueriesContext(connection) as captured:
            assert client.get(url, **headers).status_code == 200
        return len(captured)

    first = _item(client, headers)
    for n in range(3):
        _move(client, headers, first["id"], kind="receive", quantity=10 + n)
    items_one, ledger_three = count(SUPPLIES), count(f"{SUPPLIES}{first['id']}/movements/")
    low_one = count(f"{SUPPLIES}low-stock/")
    for n in range(5):
        item = _item(client, headers, name=f"Item {n}", reorder_level=1000)
        _move(client, headers, item["id"], kind="receive", quantity=5)
    for n in range(6):
        _move(client, headers, first["id"], kind="receive", quantity=1 + n)
    assert count(SUPPLIES) == items_one
    assert count(f"{SUPPLIES}{first['id']}/movements/") == ledger_three
    assert count(f"{SUPPLIES}low-stock/") == low_one
    assert SupplyItem.objects.count() == 6


def test_a_distribution_cannot_name_another_workers_visit(client, field):
    """The visit was looked up across the whole NGO: a worker could file a
    hand-out against a woman they do not work."""
    item = _item(client, field.ngo_admin())
    other_headers = field.other_worker_auth()
    other_member = register(client, other_headers)
    their_visit = sync(client, other_headers, [visit_item(other_member)]).json()["results"][0]["id"]
    handed = {
        "type": "distribution",
        "client_id": cid(),
        "supply_item": item["id"],
        "quantity": 1,
        "occurred_at": (timezone.now() - timedelta(hours=1)).isoformat(),
        "visit": their_visit,
    }

    result = sync(client, field.worker_auth(), [handed]).json()["results"][0]

    assert result["status"] == "rejected" and "visit" in result["errors"]
    assert not StockMovement.objects.exists()


def test_an_edit_racing_a_retirement_never_reactivates_the_item(client, field):
    """PATCH read the item, a retirement committed, then the PATCH's full save
    wrote is_active back: a retired item active again (12 Dec 2026)."""
    from momcare_platform.modules.pregnancy.supplies import services  # noqa: PLC0415
    from momcare_platform.modules.pregnancy.supplies.models import SupplyItem  # noqa: PLC0415

    headers = field.ngo_admin()
    item = _item(client, headers)
    stale = SupplyItem.objects.get(pk=item["id"])
    assert post(client, f"{SUPPLIES}{item['id']}/retire/", headers, {"reason": "Tender ended"}).status_code == 200

    with pytest.raises(services.SupplyError):
        services.update_item(stale, {"description": "Edited while it was retired"})

    assert SupplyItem.objects.get(pk=item["id"]).is_active is False


def test_a_ledger_period_that_is_not_a_date_is_refused_not_ignored(client, field):
    """A junk date dropped the filter and returned the whole ledger as the
    period asked for (12 Dec 2026)."""
    headers = field.ngo_admin()
    item = _item(client, headers)
    url = f"{SUPPLIES}{item['id']}/movements/"
    for params in ({"from": "abc"}, {"to": "0001-01-01"}, {"from": "2026-12-10", "to": "2026-12-01"}):
        assert client.get(url, params, **headers).status_code == 400, params
    assert client.get(url, {"from": "2026-12-01", "to": "2026-12-10"}, **headers).status_code == 200
