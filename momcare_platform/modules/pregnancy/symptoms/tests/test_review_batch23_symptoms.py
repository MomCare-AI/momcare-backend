"""Review batch 23: a danger sign filed while her episode is being ended.

Failed before the fix: the alert came back None (the episode had just ended),
so nobody was told -- while her advice said "your care team has been told".
"""

from __future__ import annotations

import pytest

from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.alerts import services as alert_services
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.symptoms.tests.test_symptom_reports import report

pytestmark = pytest.mark.django_db


def test_a_danger_sign_with_no_alert_still_reaches_the_care_team(client, clinic, monkeypatch):
    monkeypatch.setattr(alert_services, "_episode_open", lambda pregnancy: False)
    response = report(client, clinic.mother_auth, signs=["vaginal_bleeding"])
    assert response.status_code == 201, response.content
    assert not Alert.objects.filter(source=Alert.SOURCE_SYMPTOM).exists()
    told = Notification.objects.filter(notification_type="symptom_reported", message__startswith="Danger sign")
    assert told.exists()
    assert told.exclude(recipient=clinic.patient.user).count() == told.count()


def test_a_danger_sign_with_an_alert_is_not_told_twice(client, clinic):
    response = report(client, clinic.mother_auth, signs=["vaginal_bleeding"])
    assert response.status_code == 201, response.content
    assert Alert.objects.filter(source=Alert.SOURCE_SYMPTOM).exists()
    assert not Notification.objects.filter(notification_type="symptom_reported").exists()
