"""Review batch 62: a low-stock task a person closed is not reopened every
sweep while the stock stays low; stock coming in starts a new condition.

Failed before the fix: "reorder placed" (done) was opened again by the next
15-minute sweep, with a new notification to the whole NGO each time.
"""

from __future__ import annotations

import pytest

from momcare_platform.modules.pregnancy.bands import services as band_services
from momcare_platform.modules.pregnancy.bands.models import NgoTask
from momcare_platform.modules.pregnancy.supplies.tests.test_phase22_supplies import _item, _move

pytestmark = pytest.mark.django_db
LOW = NgoTask.TYPE_LOW_STOCK


def test_a_closed_low_stock_task_stays_closed_until_stock_comes_in(client, field):
    headers = field.ngo_admin()
    item = _item(client, headers, reorder_level=50)
    _move(client, headers, item["id"], kind="receive", quantity=40)
    assert band_services.generate_tasks()[LOW] == 1
    task = NgoTask.objects.get(supply_item_id=item["id"])
    band_services.complete_task(task, by=field.one.admin, note="Reorder placed")
    assert band_services.generate_tasks()[LOW] == 0
    assert band_services.generate_tasks()[LOW] == 0
    # A delivery that still leaves it low: a new condition, a new task.
    _move(client, headers, item["id"], kind="receive", quantity=5)
    assert band_services.generate_tasks()[LOW] == 1
