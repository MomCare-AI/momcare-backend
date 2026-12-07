"""The platform's band-model catalogue as production runs it: as a NOBYPASSRLS role.

Bands belong to hospitals and NGOs, so a platform admin sees none of them
without the bypass: every model counted 0 bands, and deleting one in use passed
the "is it in use?" check and failed later, in the database.
"""

import pytest
from django.conf import settings

from momcare_platform.core.ngo.tests.fixtures import MOTHER_PASSWORD
from momcare_platform.core.users.models import Role, User
from momcare_platform.core.users.tests.test_login_under_rls import _become_app_role
from momcare_platform.core.users.tests.test_self_service_under_rls import _auth, _send
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceModel

pytestmark = pytest.mark.django_db

URL = "/api/platform-admin/device-models/"


def test_platform_admin_sees_which_models_are_in_use(client, make_hospital):
    hospital = make_hospital("RLS Catalogue Hospital")
    used = DeviceModel.objects.create(manufacturer="Acme", model_name="Used")
    unused = DeviceModel.objects.create(manufacturer="Acme", model_name="Unused")
    Device.objects.create(organization=hospital.org, serial_number="RLS-1", model=used)
    User.objects.create_user(
        email="catalogue@rls.test",
        password=MOTHER_PASSWORD,
        first_name="Root",
        last_name="Admin",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )
    _become_app_role()
    headers = _auth(client, "catalogue@rls.test")

    counts = {m["model_name"]: m["device_count"] for m in _send(client, "get", URL, None, headers).json()["results"]}
    assert (counts["Used"], counts["Unused"]) == (1, 0)
    assert _send(client, "delete", f"{URL}{used.pk}/", None, headers).status_code == 409
    assert _send(client, "delete", f"{URL}{unused.pk}/", None, headers).status_code == 204
