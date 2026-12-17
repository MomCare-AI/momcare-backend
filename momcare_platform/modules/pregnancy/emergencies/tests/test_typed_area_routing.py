"""17 Dec 2026, local end-to-end check: the portal's forms keep a hospital's,
a branch's and a patient's province and city as typed words only, never the
structured area. A hospital's ambulance request therefore carried no area and
was offered to no NGO, though one covered her whole province. Routing now reads
the typed words when no area is set, exact names only."""

from __future__ import annotations

import pytest

from momcare_platform.core.geo.typed_areas import areas_named
from momcare_platform.core.ngo.tests.fixtures import district, punjab, sindh
from momcare_platform.modules.pregnancy.emergencies.models import EmergencyCase, EmergencyOffer
from momcare_platform.modules.pregnancy.emergencies.services import ambulance_cover_for

pytestmark = pytest.mark.django_db


def _typed_only(record, *, state="Punjab", city="Lahore"):
    """Her record as the enrolment form leaves it: words, no structured area."""
    record.country_code, record.state, record.city = "PK", state, city
    record.admin1 = record.admin2 = None
    record.save(update_fields=["country_code", "state", "city", "admin1", "admin2", "updated_at"])


def test_a_hospital_request_for_a_typed_address_reaches_the_ngos(client, world):
    _typed_only(world.patient)
    made = client.post(
        "/api/emergencies/",
        data={"patient": str(world.patient.pk), "severity": "urgent", "consent_confirmed": True},
        content_type="application/json",
        **world.provider_auth(),
    )
    assert made.status_code == 201, made.content
    case = EmergencyCase.objects.get(pk=made.json()["id"])
    assert (case.admin1, case.admin2, case.country_code) == (punjab(), world.lahore, "PK")
    offered = set(EmergencyOffer.objects.filter(case=case).values_list("ngo_id", flat=True))
    # The province-wide NGO and the Lahore one; never the Sindh one.
    assert offered == {world.one.ngo.pk, world.two.ngo.pk}


def test_her_birth_plan_cover_reads_a_typed_address(world):
    _typed_only(world.patient)
    user = world.patient.user
    user.admin1 = user.admin2 = None
    user.save(update_fields=["admin1", "admin2", "updated_at"])
    assert ambulance_cover_for(user.pk) is True


def test_words_name_an_area_only_when_exact(world):
    lahore = world.lahore
    assert areas_named("pk", "  punjab ", "LAHORE") == (punjab(), lahore)
    assert areas_named("PK", "Punjab", "Nowhere") == (punjab(), None)
    # The province's words unknown: a district only one province has still names both.
    assert areas_named("PK", "Panjab", "Lahore") == (punjab(), lahore)
    assert areas_named("PK", "", "Lahore") == (punjab(), lahore)
    # Never a guess: unknown words, another country, no country, or a district
    # name two provinces share give nothing.
    district("Lahore", sindh())
    assert areas_named("PK", "Panjab", "Lahore") == (None, None)
    assert areas_named("PK", "Punjab", "Lahore") == (punjab(), lahore)  # the province decides it
    assert areas_named("PK", "Somewhere", "") == (None, None)
    assert areas_named("IN", "Punjab", "Lahore")[0].country_id == "IN"  # its own Punjab, never ours
    assert areas_named("ZZ", "Punjab", "Lahore") == (None, None)
    assert areas_named("", "Punjab", "Lahore") == (None, None)
