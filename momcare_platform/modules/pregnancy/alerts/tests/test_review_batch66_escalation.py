"""Review batch 66: alert escalation.

* An alert that worsens to High after climbing to the administrator tier is
  told to every rung up to it -- the assigned clinician first (the administrator
  alone cannot acknowledge or resolve it).
* A sweep landing on an empty rung climbs at once, as the raise path does (it
  wrote "escalating" and then waited out the next rung's clock, nobody told).
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from momcare_platform.core.notifications.models import EmailOutbox, Notification
from momcare_platform.core.staff.models import Staff
from momcare_platform.modules.pregnancy.alerts import escalation
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.alerts.services import escalate_due_alerts
from momcare_platform.modules.pregnancy.alerts.tests.test_phase7_alert_emails import (  # noqa: F401 - fixtures
    HIGH,
    MEDIUM,
    emails_on,
    reading,
    world,
)

pytestmark = pytest.mark.django_db


def test_a_worsening_at_the_administrator_tier_reaches_the_clinician(world, django_capture_on_commit_callbacks):  # noqa: F811
    with django_capture_on_commit_callbacks(execute=True):
        reading(world, MEDIUM)
    alert = Alert.objects.get(pregnancy=world.pregnancy)
    with django_capture_on_commit_callbacks(execute=True):
        escalate_due_alerts(now=alert.raised_at + timedelta(minutes=181))
    alert.refresh_from_db()
    assert alert.tier == escalation.MAX_TIER
    before = Notification.objects.filter(recipient=world.doctor).count()
    with django_capture_on_commit_callbacks(execute=True):
        reading(world, HIGH)
    alert.refresh_from_db()
    assert alert.level == "high"
    assert Notification.objects.filter(recipient=world.doctor).count() > before
    assert EmailOutbox.objects.filter(recipient_user=world.doctor, critical=True, status="sent").exists()


def test_an_empty_rung_on_the_sweep_climbs_at_once(world, django_capture_on_commit_callbacks):  # noqa: F811
    with django_capture_on_commit_callbacks(execute=True):
        reading(world, HIGH)
    alert = Alert.objects.get(pregnancy=world.pregnancy)
    assert alert.tier == escalation.TIER_CLINICIAN
    Staff.objects.filter(user__in=[world.doctor, world.nurse]).update(is_active=False)
    with django_capture_on_commit_callbacks(execute=True):
        escalate_due_alerts(now=alert.raised_at + timedelta(minutes=6))
    alert.refresh_from_db()
    assert alert.tier == escalation.MAX_TIER
    # The administrator is told by this sweep, not when the next rung's clock runs out.
    assert Notification.objects.filter(recipient=world.hospital.admin).exists()
