"""Review batch 52: the postnatal weekly content is about feeding and caring
for the baby, so it is served only after a live birth."""

import pytest

from momcare_platform.modules.pregnancy.delivery.tests.conftest import record_birth

pytestmark = pytest.mark.django_db


def _baby(outcome):
    return [{"order": 1, "outcome": outcome, "sex": "female", "birth_weight_g": 2900}]


@pytest.mark.parametrize("outcome", ["fresh_stillbirth", "macerated_stillbirth", "early_neonatal_death"])
def test_no_baby_content_after_a_baby_was_not_born_alive(client, clinic, outcome):
    record_birth(client, clinic, hours_ago=30, newborns=_baby(outcome))
    body = client.get("/api/my-weekly-content/", **clinic.mother_auth).json()
    assert body["stage"] == "postnatal"
    assert body["this_week"] is None
    assert body["next_week"] is None
    assert "baby" not in body["detail"].lower()


def test_a_live_birth_still_gets_the_postnatal_weeks(client, clinic):
    record_birth(client, clinic, hours_ago=30, newborns=_baby("live_birth"))
    body = client.get("/api/my-weekly-content/", **clinic.mother_auth).json()
    assert body["stage"] == "postnatal"
    assert body["week"] == 1
    assert body["this_week"] is not None
    assert body["next_week"]["title_en"] == "Feeding your baby"


def test_the_antenatal_card_counts_gestation_on_her_branchs_day(client, clinic):
    """Review batch 52: at 01:00 in Karachi (20:00 UTC the day before) the
    card's "Gestational age (today)" used the server's UTC day, a day behind
    the schedule rows printed beside it."""
    from datetime import date, datetime, timedelta
    from datetime import timezone as dt_timezone
    from unittest import mock

    from django.utils import timezone

    from momcare_platform.core.common.obstetrics import calculate_gestational_age
    from momcare_platform.core.locations.models import Location
    from momcare_platform.modules.pregnancy.reports.models import PatientPrintout
    from momcare_platform.modules.pregnancy.reports.printouts import antenatal_card

    Location.objects.filter(pk=clinic.patient.location_id).update(timezone="Asia/Karachi")
    karachi_day = date(2026, 6, 11)
    # 30w0d on Karachi's day, so the UTC day (the 10th) reads 29w6d.
    clinic.pregnancy.edd = karachi_day + timedelta(days=70)
    clinic.pregnancy.save(update_fields=["edd"])
    printout = PatientPrintout.objects.create(
        organization=clinic.patient.organization,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        kind="antenatal_card",
        requested_by=clinic.nurse,
    )
    printout.refresh_from_db()
    fixed = datetime(2026, 6, 10, 20, 0, tzinfo=dt_timezone.utc)
    with (
        mock.patch("django.utils.timezone.now", return_value=fixed),
        mock.patch("momcare_platform.core.common.obstetrics.date") as fake_date,
    ):
        fake_date.today.return_value = date(2026, 6, 10)
        fake_date.side_effect = date
        with timezone.override("Asia/Karachi"):
            lines, _ = antenatal_card(printout)
    expected = calculate_gestational_age(clinic.pregnancy.edd, karachi_day)
    assert f"Gestational age: {expected} (today)" in lines
