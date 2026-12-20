"""Review batch 57: only the console lifts a platform suspension.

An NGO admin's "reactivate member" turned an account the platform admin had
suspended (a compromised coordinator) back on: it signed in again while the
console still read it as suspended."""

import pytest

from momcare_platform.core.ngo.tests.fixtures import PASSWORD, make_coordinator, make_ngo
from momcare_platform.core.platform_admin.tests.conftest import CONSOLE, post

pytestmark = pytest.mark.django_db

MEMBERS = "/api/ngo/members/"


def test_an_ngo_admin_cannot_undo_the_platforms_suspension(client, root, auth):
    made = make_ngo()
    ngo_admin = auth(made.admin.email, PASSWORD)
    coordinator = make_coordinator(made.ngo, "suspended@hope.test")
    response = post(client, f"{CONSOLE}/users/{coordinator.pk}/suspend/", root, {"reason": "Compromised account."})
    assert response.status_code == 200, response.content

    response = client.post(f"{MEMBERS}{coordinator.pk}/reactivate/", **ngo_admin)
    assert response.status_code == 409 and response.json()["code"] == "suspended_by_platform"
    coordinator.refresh_from_db()
    assert coordinator.is_active is False
    login = client.post(
        "/api/auth/login/",
        data={"email": coordinator.email, "password": PASSWORD},
        content_type="application/json",
    )
    assert login.status_code in (400, 401, 403)

    # Once the console reactivates, the NGO manages the account again as before.
    assert post(client, f"{CONSOLE}/users/{coordinator.pk}/reactivate/", root, {}).status_code == 200
    assert client.post(f"{MEMBERS}{coordinator.pk}/deactivate/", **ngo_admin).status_code == 200
    assert client.post(f"{MEMBERS}{coordinator.pk}/reactivate/", **ngo_admin).status_code == 200
