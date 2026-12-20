"""Review batch 62: rota and training.

Failed before the fix: a certificate (or low-stock) task a coordinator closed
while the cause remained ("refresher booked next month") was opened again by
the next 15-minute sweep, with a new notification to the whole NGO each time;
a holder who left had their task closed "Certificate renewed"; and a holder
verified their own record by unlinking their crew row, verifying, and linking
it back.
"""

from __future__ import annotations

import pytest

from momcare_platform.modules.pregnancy.bands import services as band_services
from momcare_platform.modules.pregnancy.bands.models import NgoTask
from momcare_platform.modules.pregnancy.emergencies.models import CrewMember, TrainingRecord
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import post
from momcare_platform.modules.pregnancy.emergencies.tests.test_phase22_rota_training import (  # noqa: F401
    RECORDS,
    _record,
    driver,
)

pytestmark = pytest.mark.django_db
CERT = NgoTask.TYPE_CERTIFICATION_EXPIRING


def test_a_task_a_person_closed_is_not_reopened_until_the_record_changes(client, world, driver):  # noqa: F811
    record_id = post(
        client, RECORDS, world.ngo_one(), _record({"crew_member": str(driver.pk)}, expires_in_days=5)
    ).json()["id"]
    assert band_services.generate_tasks()[CERT] == 1
    task = NgoTask.objects.get(training_record_id=record_id)
    band_services.complete_task(task, by=world.one.admin, note="Refresher booked for next month")
    assert band_services.generate_tasks()[CERT] == 0
    assert NgoTask.objects.filter(training_record_id=record_id).count() == 1
    # The record is edited (a new, still-close expiry): a new condition, a new task.
    record = TrainingRecord.objects.get(pk=record_id)
    record.note = "Refresher moved"
    record.save()
    assert band_services.generate_tasks()[CERT] == 1


def test_a_holder_who_left_is_not_closed_as_renewed(client, world, driver):  # noqa: F811
    record_id = post(
        client, RECORDS, world.ngo_one(), _record({"crew_member": str(driver.pk)}, expires_in_days=5)
    ).json()["id"]
    band_services.generate_tasks()
    CrewMember.objects.filter(pk=driver.pk).update(is_active=False)
    assert band_services.generate_tasks()["closed_renewed"] == 0
    task = NgoTask.objects.get(training_record_id=record_id)
    assert task.status == "cancelled" and task.resolution_note == "The holder has left"


def test_unlinking_and_relinking_a_crew_account_clears_a_self_verification(client, world, driver):  # noqa: F811
    crew = f"/api/ngo/crew/{driver.pk}/"
    linked = client.patch(
        crew, {"user": str(world.coordinator.pk)}, content_type="application/json", **world.ngo_one()
    )
    assert linked.status_code == 200, linked.content
    record_id = post(
        client, RECORDS, world.ngo_one(), _record({"crew_member": str(driver.pk)}, expires_in_days=90)
    ).json()["id"]
    assert post(client, f"{RECORDS}{record_id}/verify/", world.coordinator_auth()).status_code == 403
    auth = world.coordinator_auth()
    assert client.patch(crew, {"user": None}, content_type="application/json", **auth).status_code == 200
    assert post(client, f"{RECORDS}{record_id}/verify/", auth).status_code == 200
    relinked = client.patch(crew, {"user": str(world.coordinator.pk)}, content_type="application/json", **auth)
    assert relinked.status_code == 200
    record = TrainingRecord.objects.get(pk=record_id)
    assert record.verified_by_id is None and record.verified_at is None
