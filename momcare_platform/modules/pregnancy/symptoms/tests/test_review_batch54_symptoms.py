"""Review batch 54: a new danger sign on an acknowledged symptom alert reaches
the care team again; the alert's reason keeps the sign that made it High;
her advice covers her own emergency and her baby's."""

import pytest

from momcare_platform.core.notifications.models import Notification
from momcare_platform.modules.pregnancy.alerts import services as alert_services
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.delivery.tests.conftest import record_birth

pytestmark = pytest.mark.django_db
MINE = "/api/my-symptoms/"


def report(client, clinic, *signs):
    response = client.post(MINE, data={"signs": list(signs)}, content_type="application/json", **clinic.mother_auth)
    assert response.status_code == 201, response.content
    return response.json()


def _staff_notices(clinic):
    return Notification.objects.exclude(recipient=clinic.patient.user).count()


def _acknowledged(clinic):
    alert = Alert.objects.get(pregnancy=clinic.pregnancy, source=Alert.SOURCE_SYMPTOM)
    alert_services.acknowledge_alert(alert, clinic.provider)
    return alert


def test_a_new_emergency_sign_reopens_the_acknowledged_alert(client, clinic):
    report(client, clinic, "vaginal_bleeding")
    alert = _acknowledged(clinic)
    before = _staff_notices(clinic)
    report(client, clinic, "convulsions")
    alert.refresh_from_db()
    assert alert.status == Alert.STATUS_OPEN
    assert _staff_notices(clinic) > before


def test_her_babys_new_emergency_reopens_it_after_the_birth(client, clinic):
    record_birth(client, clinic, hours_ago=30)
    report(client, clinic, "heavy_bleeding_after_birth")
    alert = _acknowledged(clinic)
    before = _staff_notices(clinic)
    report(client, clinic, "newborn_convulsions")
    alert.refresh_from_db()
    assert alert.status == Alert.STATUS_OPEN and "Newborn" in alert.reason_text
    assert _staff_notices(clinic) > before


def test_the_same_sign_again_folds_in_quietly(client, clinic):
    report(client, clinic, "vaginal_bleeding")
    alert = _acknowledged(clinic)
    before = _staff_notices(clinic)
    report(client, clinic, "vaginal_bleeding")
    alert.refresh_from_db()
    assert alert.status == Alert.STATUS_ACKNOWLEDGED
    assert _staff_notices(clinic) == before


def test_a_babys_emergency_is_not_cut_from_a_long_reason(client, clinic):
    record_birth(client, clinic, hours_ago=30)
    report(
        client,
        clinic,
        "breast_pain_redness",
        "foul_smelling_discharge",
        "perineal_pain_pus",
        "urine_dribbling_pain",
        "calf_pain_swelling",
        "newborn_convulsions",
    )
    alert = Alert.objects.get(pregnancy=clinic.pregnancy, source=Alert.SOURCE_SYMPTOM)
    assert alert.level == "high" and "Newborn: " in alert.reason_text and "fits" in alert.reason_text


def test_the_sign_that_made_it_high_is_on_the_reason(client, clinic):
    record_birth(client, clinic, hours_ago=30)
    for sign in ("breast_pain_redness", "foul_smelling_discharge", "perineal_pain_pus", "urine_dribbling_pain"):
        report(client, clinic, sign)
    report(client, clinic, "heavy_bleeding_after_birth")
    alert = Alert.objects.get(pregnancy=clinic.pregnancy, source=Alert.SOURCE_SYMPTOM)
    assert alert.level == "high"
    assert "Heavy bleeding" in alert.reason_text and len(alert.reason_text) <= 255


def test_her_advice_covers_both_emergencies(client, clinic):
    record_birth(client, clinic, hours_ago=30)
    advice = report(client, clinic, "heavy_bleeding_after_birth", "newborn_convulsions")["advice"]
    assert "Go to the hospital" in advice["en"] and "baby" in advice["en"]
