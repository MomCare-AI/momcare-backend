"""Review batch 24: times shown to the ward and on paper are the ward's own.

Each test failed before its fix (the server's zone is UTC): the task-assigned
notice said "due 04:00" for 09:00 in Karachi, the handover prefill quoted an
alert "since" the UTC hour, and the printed card stamped every time in UTC.
"""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from momcare_platform.core.locations.models import Location
from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.clinical_tasks.tests.test_phase17_handovers import high_reading
from momcare_platform.modules.pregnancy.clinical_tasks.tests.test_phase17_tasks import new_task
from momcare_platform.modules.pregnancy.reports.tests.test_phase18_printouts import pdf_text, printouts_url

pytestmark = pytest.mark.django_db

KARACHI = ZoneInfo("Asia/Karachi")


def test_the_task_notice_gives_the_due_time_on_the_wards_clock(client, ward):
    Location.objects.filter(pk=ward.main.pk).update(timezone="Asia/Karachi")
    due = timezone.now() + timedelta(hours=3)
    new_task(client, ward, assigned_to=str(ward.provider.staff.pk), due_at=due.isoformat())
    notice = Notification.objects.get(recipient=ward.provider, notification_type="task_assigned")
    assert f"due {timezone.localtime(due, KARACHI):%d %b %H:%M}" in notice.message


def test_the_handover_prefill_quotes_the_wards_clock(client, ward):
    Location.objects.filter(pk=ward.main.pk).update(timezone="Asia/Karachi")
    high_reading(ward.pregnancy)
    raised = Alert.objects.get(pregnancy=ward.pregnancy).raised_at
    body = client.get("/api/handovers/prefill/", {"location": str(ward.main.pk)}, **ward.nurse_auth).json()
    first = body["items"][0]
    assert f"since {timezone.localtime(raised, KARACHI):%d %b %H:%M}" in first["situation"]


def test_the_printed_card_is_stamped_in_her_hospitals_zone(client, clinic):
    from momcare_platform.modules.pregnancy.delivery.tests.conftest import post  # noqa: PLC0415

    Location.objects.filter(pk=clinic.patient.location_id).update(timezone="Asia/Karachi")
    body = post(client, printouts_url(clinic.pregnancy), clinic.nurse_auth, {"kind": "antenatal_card"}).json()
    text = pdf_text(client, body)
    assert "PKT" in text and " UTC" not in text
