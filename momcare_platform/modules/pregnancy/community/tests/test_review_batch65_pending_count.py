"""Review batch 65: the dashboard's pending-referral count follows the inbox's
branch reach (another branch's staff were told of referrals they cannot open)."""

import pytest
from django.conf import settings

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.locations.models import Location
from momcare_platform.modules.pregnancy.community.tests.conftest import login, register, sync
from momcare_platform.modules.pregnancy.community.tests.test_phase21_referrals import _referral_visit

pytestmark = pytest.mark.django_db


def _referral_to(client, field, branch):
    headers = field.worker_auth()
    visit = _referral_visit(field, register(client, headers))
    visit["referral"]["to_location"] = str(branch.pk)
    assert sync(client, headers, [visit]).json()["results"][0]["status"] == "created"


def test_another_branchs_referral_is_not_counted_for_its_staff(client, field, make_staff):
    gulberg = Location.objects.create(organization=field.hospital.org, name="Gulberg Branch")
    model_town = Location.objects.create(organization=field.hospital.org, name="Model Town")
    outsider = make_staff(field.hospital.org, settings.ROLE_CARE_MANAGER, "cm2@services.test")
    outsider.locations.add(model_town)
    _referral_to(client, field, gulberg)
    auth = login(client, outsider.email, DEFAULT_PASSWORD)
    inbox = client.get("/api/community-referrals/", {"status": "open"}, **auth).json()
    kpis = client.get("/api/patients/dashboard-kpis/", **auth).json()
    assert inbox["count"] == 0
    assert kpis["community_referrals_pending"] == 0


def test_the_hospital_admin_still_counts_every_branch(client, field):
    gulberg = Location.objects.create(organization=field.hospital.org, name="Gulberg Branch")
    _referral_to(client, field, gulberg)
    kpis = client.get("/api/patients/dashboard-kpis/", **field.hospital_admin()).json()
    assert kpis["community_referrals_pending"] == 1
