"""Review batch 24: band applications and the offline sweep.

Each test failed before its fix:
- a hospital could apply again for a woman whose approved application was
  still waiting for its band, so she could be allocated two bands (her own app
  refused the same case);
- an offline-band task stayed open after the band synced again, so the
  coordinator chased a band that was fine and, when it really went quiet
  later, no new task opened (one open task per band and kind).
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.ngo.tests.fixtures import enrol, make_app_mother, punjab
from momcare_platform.modules.pregnancy.bands import services
from momcare_platform.modules.pregnancy.bands.models import BandApplication, NgoTask
from momcare_platform.modules.pregnancy.bands.tests.test_applications import world  # noqa: F401 -- fixture
from momcare_platform.modules.pregnancy.bands.tests.test_tasks import lent  # noqa: F401 -- fixture
from momcare_platform.modules.pregnancy.vitals.models import Device

pytestmark = pytest.mark.django_db

HOSPITAL_APPS = "/api/band-applications/"


def test_a_hospital_cannot_apply_again_while_her_approved_band_is_waiting(client, world, make_hospital, auth):  # noqa: F811
    hospital = make_hospital("Second Ask Hospital")
    patient = enrol(make_app_mother("twice@app.test", first_name="Hina"), hospital)
    patient.admin1 = punjab()
    patient.save(update_fields=["admin1", "updated_at"])
    staff = auth(hospital.admin.email)
    body = {"patient": str(patient.pk), "ngo": str(world.ngo.pk), "note": "", "consent_confirmed": True}
    first = client.post(HOSPITAL_APPS, data=body, content_type="application/json", **staff)
    assert first.status_code == 201, first.content
    BandApplication.objects.filter(pk=first.json()["id"]).update(status=BandApplication.STATUS_APPROVED)

    again = client.post(HOSPITAL_APPS, data=body, content_type="application/json", **staff)
    assert again.status_code == 409 and again.json()["code"] == "already_applied"


def _sweep(now=None):
    with bypass_rls():
        return services.generate_tasks(now=now)


def test_an_offline_task_closes_once_the_band_syncs_again(lent):  # noqa: F811
    Device.objects.filter(pk=lent.band.pk).update(last_seen_at=timezone.now() - timedelta(hours=6))
    assert _sweep()["band_offline"] == 1
    task = NgoTask.objects.get(task_type=NgoTask.TYPE_BAND_OFFLINE)

    Device.objects.filter(pk=lent.band.pk).update(last_seen_at=timezone.now())
    _sweep()
    task.refresh_from_db()
    assert task.status == NgoTask.STATUS_DONE and task.resolution_note

    # Quiet again later: a new task opens.
    later = timezone.now() + timedelta(hours=6)
    assert _sweep(now=later)["band_offline"] == 1


def test_a_still_quiet_band_keeps_its_task(lent):  # noqa: F811
    Device.objects.filter(pk=lent.band.pk).update(last_seen_at=timezone.now() - timedelta(hours=6))
    _sweep()
    _sweep()
    assert NgoTask.objects.get(task_type=NgoTask.TYPE_BAND_OFFLINE).status in NgoTask.OPEN_STATUSES
