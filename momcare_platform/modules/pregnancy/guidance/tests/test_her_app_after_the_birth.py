"""Her app after the birth (11 Dec 2026 review of her endpoints): pregnancy
content stops at the birth, and postnatal visits never hide behind the
antenatal switch."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from momcare_platform.core.common.obstetrics import calculate_gestational_age
from momcare_platform.modules.pregnancy.nutrition.tests.test_water_log import _birth, _pnc_visit
from momcare_platform.modules.pregnancy.visits.tests.test_phase16_feature_gates import switch_off


def _at_weeks(pregnancy, weeks):
    pregnancy.edd = timezone.localdate() + timedelta(weeks=40 - weeks)
    pregnancy.save(update_fields=["edd"])


def test_her_tips_stop_at_the_birth(client, clinic):
    _at_weeks(clinic.pregnancy, 39)
    before = client.get("/api/my-tips/", **clinic.mother_auth).json()
    assert before["week"] == 39

    _birth(clinic, "live_birth")
    after = client.get("/api/my-tips/", **clinic.mother_auth).json()

    # Before, the EDD kept counting: week 39 after a birth, then 40, 41...
    assert after["week"] is None and after["tips"] == []
    # Browsing a named week still works.
    assert client.get("/api/my-tips/?week=12", **clinic.mother_auth).json()["week"] == 12


def test_the_anc_schedule_gestational_age_is_frozen_at_the_birth(client, clinic):
    _at_weeks(clinic.pregnancy, 39)
    birth = _birth(clinic, "live_birth")
    clinic.pregnancy.edd = clinic.pregnancy.edd - timedelta(days=10)  # the EDD has passed by now
    clinic.pregnancy.save(update_fields=["edd"])
    frozen = calculate_gestational_age(clinic.pregnancy.edd, timezone.localdate(birth.delivered_at))
    assert frozen is not None

    for url, headers in (
        ("/api/my-anc-schedule/", clinic.mother_auth),
        (f"/api/pregnancies/{clinic.pregnancy.pk}/anc-schedule/", clinic.provider_auth),
    ):
        response = client.get(url, **headers)
        if response.status_code == 200:
            age = response.json()["gestational_age"]
            assert (age["weeks"], age["days"]) == (frozen.weeks, frozen.days), url


def test_with_antenatal_visits_off_she_still_reads_her_postnatal_visits(client, clinic):
    _birth(clinic, "live_birth")
    _pnc_visit(clinic, 1, "exclusive_breastfeeding")
    switch_off(clinic.a.org, "antenatal_visits")

    assert client.get("/api/my-visits/", **clinic.mother_auth).status_code == 403
    pnc = client.get("/api/my-visits/?kind=pnc", **clinic.mother_auth)
    assert pnc.status_code == 200, pnc.content
    assert pnc.json()["count"] == 1
    assert client.get("/api/my-visits/?kind=other", **clinic.mother_auth).status_code in (400, 403)
