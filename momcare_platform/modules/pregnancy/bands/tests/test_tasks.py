"""NGO field follow-up tasks (Phase 10A): generated for offline bands, repeated
low battery and returns due; idempotent; worked and completed by coordinators."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.ngo.tests.fixtures import PASSWORD, make_coordinator, make_ngo
from momcare_platform.modules.pregnancy.bands import services
from momcare_platform.modules.pregnancy.bands.models import BandLoan, NgoTask
from momcare_platform.modules.pregnancy.bands.tasks import generate_ngo_tasks_task
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceEvent

pytestmark = pytest.mark.django_db

TASKS = "/api/ngo/tasks/"


@pytest.fixture
def lent(make_hospital, auth):
    made = make_ngo(band_code="TK")
    hospital = make_hospital("Task Hospital")
    band = services.add_bands(made.ngo, batch="T", by=made.admin, quantity=1)[0]
    loan = services.lend_to_hospital(
        band,
        organization_id=hospital.org.pk,
        by=made.admin,
        subsidy_level="standard",
        due_back_on=(timezone.now() + timedelta(days=30)).date(),
    )
    # Lent a day ago, so the tests' syncs hours back fall inside this loan
    # (a sync before the loan is the previous holder's: review batch 60).
    BandLoan.objects.filter(pk=loan.pk).update(loaned_at=timezone.now() - timedelta(days=1))
    loan.refresh_from_db()
    made.band, made.loan, made.hospital = band, loan, hospital
    made.headers = auth(made.admin.email, PASSWORD)
    return made


def generate(now=None):
    with bypass_rls():
        return services.generate_tasks(now=now)


def test_an_offline_band_opens_one_task(lent):
    Device.objects.filter(pk=lent.band.pk).update(last_seen_at=timezone.now() - timedelta(hours=3))
    assert generate()["band_offline"] == 0
    Device.objects.filter(pk=lent.band.pk).update(last_seen_at=timezone.now() - timedelta(hours=5))
    assert generate()["band_offline"] == 1
    assert generate()["band_offline"] == 0  # idempotent
    task = NgoTask.objects.get(task_type="band_offline")
    assert task.ngo == lent.ngo and task.device == lent.band and task.loan == lent.loan
    assert task.due_at > timezone.now()


def test_a_band_never_synced_counts_from_the_loan(lent):
    assert generate(now=timezone.now() + timedelta(hours=5))["band_offline"] == 1


def test_repeated_low_battery(lent):
    for _ in range(2):
        DeviceEvent.objects.create(
            organization=lent.hospital.org, device=lent.band, event_type=DeviceEvent.TYPE_LOW_BATTERY
        )
    Device.objects.filter(pk=lent.band.pk).update(last_seen_at=timezone.now())
    assert generate()["low_battery_repeated"] == 1
    assert generate()["low_battery_repeated"] == 0


def test_return_due(lent):
    assert generate()["return_due"] == 0
    assert generate(now=timezone.now() + timedelta(days=28))["return_due"] == 1


def test_command_and_beat_task_run_the_same_sweep(lent):
    Device.objects.filter(pk=lent.band.pk).update(last_seen_at=timezone.now() - timedelta(hours=9))
    call_command("generate_ngo_tasks")
    assert NgoTask.objects.filter(task_type="band_offline").count() == 1
    assert generate_ngo_tasks_task()["band_offline"] == 0


def test_list_update_complete(client, lent, auth):
    Device.objects.filter(pk=lent.band.pk).update(last_seen_at=timezone.now() - timedelta(hours=9))
    generate()
    rows = client.get(TASKS, **lent.headers).json()["results"]
    assert len(rows) == 1 and rows[0]["type"] == "band_offline" and rows[0]["band_serial"] == lent.band.serial_number
    task_id = rows[0]["id"]
    coordinator = make_coordinator(lent.ngo, "field@tasks.test")
    response = client.patch(
        f"{TASKS}{task_id}/",
        data={"assigned_to": str(coordinator.pk), "status": "in_progress"},
        content_type="application/json",
        **lent.headers,
    )
    assert response.status_code == 200 and response.json()["assigned_to"]["id"] == str(coordinator.pk)
    mine = auth(coordinator.email, PASSWORD)
    assert client.get(f"{TASKS}?assigned_to=me", **mine).json()["count"] == 1
    response = client.post(
        f"{TASKS}{task_id}/complete/",
        data={"note": "Visited; band was in a drawer."},
        content_type="application/json",
        **mine,
    )
    assert response.status_code == 200 and response.json()["status"] == "done"
    assert client.post(f"{TASKS}{task_id}/complete/", **mine).status_code == 400
    assert client.get(TASKS, **lent.headers).json()["count"] == 0
    assert client.get(f"{TASKS}?status=all", **lent.headers).json()["count"] == 1


def test_a_coordinator_cannot_work_someone_elses_task(client, lent, auth):
    generate(now=timezone.now() + timedelta(hours=6))
    task = NgoTask.objects.get()
    owner = make_coordinator(lent.ngo, "owner@tasks.test")
    task.assigned_to = owner
    task.save()
    other = make_coordinator(lent.ngo, "other@tasks.test")
    headers = auth(other.email, PASSWORD)
    assert client.post(f"{TASKS}{task.pk}/complete/", **headers).status_code == 403
    assert (
        client.patch(
            f"{TASKS}{task.pk}/", data={"status": "cancelled"}, content_type="application/json", **headers
        ).status_code
        == 403
    )


def test_assigning_to_another_ngos_member_is_refused(client, lent):
    generate(now=timezone.now() + timedelta(hours=6))
    task = NgoTask.objects.get()
    stranger = make_ngo("Stranger NGO", band_code="ST").admin
    response = client.patch(
        f"{TASKS}{task.pk}/", data={"assigned_to": str(stranger.pk)}, content_type="application/json", **lent.headers
    )
    assert response.status_code == 400


def test_returning_the_band_closes_its_tasks(client, lent):
    generate(now=timezone.now() + timedelta(days=28))
    assert NgoTask.objects.filter(status__in=NgoTask.OPEN_STATUSES).count() >= 1
    client.post(f"/api/ngo/bands/{lent.band.pk}/return/", **lent.headers)
    assert not NgoTask.objects.filter(status__in=NgoTask.OPEN_STATUSES).exists()


def test_dashboard_counts(client, lent):
    generate(now=timezone.now() + timedelta(hours=6))
    body = client.get("/api/ngo/dashboard/", **lent.headers).json()
    assert body["loans"] == {"open": 1, "to_mothers": 0, "to_hospitals": 1, "due_back_this_week": 0}
    assert body["tasks"]["open"] == 1
    assert body["members"]["active"] == 1
    assert body["service_areas"] == 1
    assert body["bands"]["total"] == 1
