"""Review batch 43: a hospital is never left without an active administrator.

Failed before the fix: a hospital admin could deactivate or demote the only
other admin (or themselves), leaving nobody able to manage staff; and a role
change alone made a branchless admin a nurse with no branch.
"""

import json

import pytest
from django.conf import settings

from momcare_platform.core.locations.models import Location

pytestmark = pytest.mark.django_db


def _patch(client, headers, url, body):
    return client.patch(url, data=json.dumps(body), content_type="application/json", **headers)


def test_the_only_other_admin_cannot_be_deactivated_or_demoted(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Last Admin Hospital")
    second = make_staff(hospital.org, settings.ROLE_HOSPITAL_ADMIN, "second@lastadmin.test")
    # The founding admin leaves: the second becomes the only active one.
    hospital.admin.is_active = False
    hospital.admin.save(update_fields=["is_active", "updated_at"])
    headers = auth("second@lastadmin.test")
    staff_id = second.staff.pk

    response = client.post(f"/api/staff/{staff_id}/deactivate/", **headers)
    assert response.status_code == 400, response.content
    assert "only active administrator" in response.json()["detail"]

    location = Location.objects.create(organization=hospital.org, name="Main")
    response = _patch(
        client, headers, f"/api/staff/{staff_id}/", {"role_code": "nurse", "locations": [str(location.pk)]}
    )
    assert response.status_code == 400, response.content
    assert "role_code" in response.json()


def test_with_another_admin_a_demotion_still_needs_a_branch(client, make_hospital, make_staff, auth):
    hospital = make_hospital("Two Admin Hospital")
    second = make_staff(hospital.org, settings.ROLE_HOSPITAL_ADMIN, "second@twoadmin.test")
    headers = auth(hospital.admin.email, hospital.password)

    response = _patch(client, headers, f"/api/staff/{second.staff.pk}/", {"role_code": "nurse"})
    assert response.status_code == 400, response.content
    assert "locations" in response.json()

    location = Location.objects.create(organization=hospital.org, name="Main")
    response = _patch(
        client, headers, f"/api/staff/{second.staff.pk}/", {"role_code": "nurse", "locations": [str(location.pk)]}
    )
    assert response.status_code == 200, response.content
