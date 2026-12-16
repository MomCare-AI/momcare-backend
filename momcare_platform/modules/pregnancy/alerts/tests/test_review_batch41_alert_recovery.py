"""Review batch 41: an alert recovers only on readings that measured its
trigger again, and deactivated staff are not alert recipients."""

from __future__ import annotations

import pytest
from django.conf import settings

from momcare_platform.modules.pregnancy.alerts import escalation
from momcare_platform.modules.pregnancy.alerts import services as alert_services
from momcare_platform.modules.pregnancy.alerts.models import Alert

from .test_phase3_alerts import NET_HIGH, NORMAL, live_alert, reading, setup  # noqa: F401

pytestmark = pytest.mark.django_db

WITHOUT_SPO2 = {k: v for k, v in NORMAL.items() if k != "spo2"}


def test_lows_that_never_measured_the_trigger_do_not_close_it(setup):  # noqa: F811
    """Low oxygen raised it; six normal readings with no oxygen value say
    nothing about her oxygen, so the alert stays open."""
    _, _, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=60)
    for minutes_ago in (55, 50, 45, 40, 35, 29, 20):
        reading(pregnancy, WITHOUT_SPO2, minutes_ago=minutes_ago)

    assert live_alert(pregnancy) is not None


def test_lows_that_measured_it_again_close_it(setup):  # noqa: F811
    _, _, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=60)
    for minutes_ago in (55, 50, 45, 40, 35, 29):
        reading(pregnancy, NORMAL, minutes_ago=minutes_ago)

    alert = Alert.objects.get(pregnancy=pregnancy)
    assert alert.resolution == Alert.RESOLUTION_RECOVERED


def test_deactivated_staff_are_not_told(setup, make_staff):  # noqa: F811
    hospital, _, nurse, pregnancy = setup()
    admin = make_staff(hospital.org, settings.ROLE_HOSPITAL_ADMIN, "admin@steady.test")
    reading(pregnancy, NET_HIGH, minutes_ago=5)
    alert = live_alert(pregnancy)

    ward = alert_services.recipients_for_tier(alert, escalation.TIER_WARD)
    admins = alert_services.recipients_for_tier(alert, escalation.TIER_ADMIN)
    assert nurse in ward
    assert admin in admins

    nurse.staff.is_active = False
    nurse.staff.save(update_fields=["is_active"])
    admin.staff.is_active = False
    admin.staff.save(update_fields=["is_active"])

    assert nurse not in alert_services.recipients_for_tier(alert, escalation.TIER_WARD)
    assert admin not in alert_services.recipients_for_tier(alert, escalation.TIER_ADMIN)


def test_a_jump_past_the_clinical_team_still_tells_them(setup):  # noqa: F811
    """A High alert left at tier 1 for hours (sharpened late, or a late sweep)
    lands on the administrator in one step; the ward is told too."""
    from datetime import timedelta  # noqa: PLC0415

    from django.utils import timezone  # noqa: PLC0415

    from momcare_platform.core.notifications.models import Notification  # noqa: PLC0415

    _, _, nurse, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=1)
    alert = live_alert(pregnancy)
    assert alert.level == Alert.LEVEL_HIGH and alert.tier == escalation.TIER_CLINICIAN
    Notification.objects.all().delete()

    alert_services.escalate_due_alerts(now=timezone.now() + timedelta(hours=4))
    alert.refresh_from_db()
    assert alert.tier == escalation.TIER_ADMIN
    assert Notification.objects.filter(recipient=nurse).exists()


def test_resolved_alerts_list_newest_first(client, setup, auth):  # noqa: F811
    from datetime import timedelta  # noqa: PLC0415

    from django.utils import timezone  # noqa: PLC0415

    hospital, doctor, _, pregnancy = setup()
    reading(pregnancy, NET_HIGH, minutes_ago=5)
    old = live_alert(pregnancy)
    now = timezone.now()
    Alert.objects.filter(pk=old.pk).update(status=Alert.STATUS_RESOLVED, resolved_at=now - timedelta(days=30))
    newer = Alert.objects.create(
        pregnancy=pregnancy,
        source=Alert.SOURCE_SYMPTOM,
        level=Alert.LEVEL_MEDIUM,
        tier=escalation.TIER_CLINICIAN,
        status=Alert.STATUS_RESOLVED,
        resolved_at=now,
    )
    rows = client.get("/api/alerts/?status=resolved", **auth(doctor.email)).json()["results"]
    assert [r["id"] for r in rows] == [str(newer.pk), str(old.pk)]
