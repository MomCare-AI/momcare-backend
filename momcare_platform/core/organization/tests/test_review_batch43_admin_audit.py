"""Review batch 43: retiring or restoring a hospital's access from Django admin
is audited like every other platform-admin action, and the access fields are
not editable on the form.

Failed before the fix: the bulk actions wrote no PlatformAuditLog row, and
``is_active`` could be ticked on the edit page with no stamp and no audit.
"""

from __future__ import annotations

import pytest
from django.conf import settings
from django.contrib.admin.sites import site

from momcare_platform.core.organization.models import Organization
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users.models import Role, User

pytestmark = pytest.mark.django_db

CHANGELIST = f"/{settings.ADMIN_URL}organization/organization/"


@pytest.fixture
def root(client):
    user = User.objects.create_user(
        email="root-b43@momcare.test",
        password="Root-Pass-12345",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_staff=True,
        is_superuser=True,
    )
    client.force_login(user)
    return user


def _run(client, action, org):
    return client.post(CHANGELIST, {"action": action, "_selected_action": [str(org.pk)]})


def test_admin_deactivate_and_reactivate_are_audited(client, root, make_hospital):
    org = make_hospital("Audited Hospital").org
    assert _run(client, "deactivate_hospitals", org).status_code == 302
    org.refresh_from_db()
    assert org.is_active is False
    row = PlatformAuditLog.objects.get(action="hospital.deactivate_access", target_id=str(org.pk))
    assert row.actor_id == root.pk

    assert _run(client, "reactivate_hospitals", org).status_code == 302
    org.refresh_from_db()
    assert org.is_active is True
    assert PlatformAuditLog.objects.filter(action="hospital.reactivate_access", target_id=str(org.pk)).exists()


def test_access_fields_are_read_only_on_the_form(rf, root):
    request = rf.get("/")
    request.user = root
    readonly = site._registry[Organization].get_readonly_fields(request)
    assert {"is_active", "deactivated_at", "deactivation_reason"} <= set(readonly)
