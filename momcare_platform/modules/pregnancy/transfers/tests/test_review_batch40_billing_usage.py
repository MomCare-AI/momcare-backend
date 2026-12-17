"""Review batch 40: billing counts her at the hospital that held her.

Failed before the fix: accepting a transfer moves her pregnancy and (in the
database) her readings to the receiver, so a month not yet invoiced billed the
receiver for weeks it never had her, and the sender's usage lost them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from django.apps import apps

from momcare_platform.core.billing import usage as usage_module
from momcare_platform.core.billing.tests.conftest import last_month_start, reading
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.patients.models import Pregnancy
from momcare_platform.modules.pregnancy.transfers.tests.test_review_batch27_corrections import _accept

pytestmark = pytest.mark.django_db


def test_a_transfer_leaves_the_senders_months_with_the_sender(client, world):
    sender, receiver = world.sender.org.pk, world.receiver.org.pk
    last = usage_module.Month.of(last_month_start())
    this = usage_module.Month.of(datetime.now(UTC).date())
    Pregnancy.objects.filter(pk=world.pregnancy.pk).update(created_at=last.since + timedelta(days=1))
    for day in (2, 5, 9):
        reading(world.pregnancy, created_at=last.since + timedelta(days=day))
    model = apps.get_model("monitoring", "VitalReading")
    with bypass_rls():
        this_month_before = model.objects.filter(pregnancy=world.pregnancy, created_at__gte=this.since).count()

    _accept(client, world)
    reading(world.pregnancy)  # at the receiver, after the transfer

    with bypass_rls():
        before = usage_module.usage_for([sender, receiver], last)
        during = usage_module.usage_for([sender, receiver], this)
        alone = usage_module.usage_for([sender], last)
    # Last month she was only ever at the sender.
    assert (before[sender]["active_pregnancies"], before[sender]["readings"]) == (1, 3)
    assert (before[receiver]["active_pregnancies"], before[receiver]["readings"]) == (0, 0)
    assert alone[sender] == before[sender]
    # This month both held her: each counts her once, and each reading where it was taken.
    assert during[sender]["active_pregnancies"] == during[receiver]["active_pregnancies"] == 1
    assert (during[sender]["readings"], during[receiver]["readings"]) == (this_month_before, 1)
    assert during[receiver]["readings_by_source"]["manual"] == 1


def test_a_later_second_transfer_does_not_bill_a_month_the_hospital_never_had(client, world):
    """Review batch 50: with two transfers after a month (A->B, then B->A),
    that month was billed to B too -- every sender decided after the month
    began was counted, even one that only received her later."""
    sender, receiver = world.sender.org.pk, world.receiver.org.pk
    last = usage_module.Month.of(last_month_start())
    this = usage_module.Month.of(datetime.now(UTC).date())
    Pregnancy.objects.filter(pk=world.pregnancy.pk).update(created_at=last.since + timedelta(days=1))
    _accept(client, world)
    transfer = apps.get_model("transfers", "PatientTransfer")
    with bypass_rls():
        first = transfer.objects.get(patient=world.pregnancy.patient, status="completed")
        transfer.objects.filter(pk=first.pk).update(decided_at=this.since + timedelta(hours=1))
        back = transfer.objects.get(pk=first.pk)
        back.pk = None
        back.from_organization_id, back.to_organization_id = receiver, sender
        back.decided_at = this.since + timedelta(hours=2)
        back.save()
        before = usage_module.usage_for([sender, receiver], last)
    assert before[sender]["active_pregnancies"] == 1
    assert before[receiver]["active_pregnancies"] == 0
