"""Review batch 49: an alert closes "recovered" only once every metric that
kept it going was measured normal again -- not just the metrics on the
reading it currently shows (a repoint or a worsening swapped it)."""

import pytest

from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.alerts.tests.test_phase3_alerts import (  # noqa: F401 - fixture
    NET_HIGH,
    NORMAL,
    live_alert,
    reading,
    setup,
)

pytestmark = pytest.mark.django_db

WITHOUT_SPO2 = {k: v for k, v in NORMAL.items() if k != "spo2"}
MEDIUM_BP_NO_SPO2 = {**WITHOUT_SPO2, "systolic_bp": 145, "diastolic_bp": 95}


def test_a_repointed_alert_waits_for_what_raised_it(setup):  # noqa: F811
    _, _, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=70)  # SpO2 raised it
    reading(pregnancy, MEDIUM_BP_NO_SPO2, minutes_ago=65)  # repointed: BP, no SpO2
    assert live_alert(pregnancy) is not None
    for minutes in (55, 50, 45, 40, 35, 29):
        reading(pregnancy, WITHOUT_SPO2, minutes_ago=minutes)  # BP normal, SpO2 never taken
    alert = Alert.objects.get(pregnancy=pregnancy)
    assert alert.status in Alert.LIVE_STATUSES, alert.resolution
    # SpO2 measured normal again (with BP): now it recovers.
    for minutes in (25, 20, 15, 10, 5, 1):
        reading(pregnancy, NORMAL, minutes_ago=minutes)
    alert.refresh_from_db()
    assert alert.status == Alert.STATUS_RESOLVED


def test_the_unanswered_count_ignores_the_list_filters(client, setup, auth):  # noqa: F811
    _, doctor, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=5)
    assert live_alert(pregnancy).status == Alert.STATUS_OPEN
    headers = auth(doctor.email)
    for params in ({}, {"status": "resolved"}, {"source": "symptom"}):
        body = client.get("/api/alerts/", params, **headers).json()
        assert body["unacknowledged"] == 1, (params, body)
