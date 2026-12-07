"""Platform summary templates as production runs them: as a NOBYPASSRLS role.

A platform template has no hospital, so its policy accepts a write only under
the bypass. These views relied on the sign-in's bypass leaking into the rest of
the request until Phase 1 closed that leak; saving a template then answered 500.
"""

from unittest.mock import patch

import pytest
from django.conf import settings

from momcare_platform.core.ai.models import AISummaryTemplate
from momcare_platform.core.ngo.tests.fixtures import MOTHER_PASSWORD
from momcare_platform.core.users.models import Role, User
from momcare_platform.core.users.tests.test_login_under_rls import _become_app_role
from momcare_platform.core.users.tests.test_self_service_under_rls import _auth, _send

pytestmark = pytest.mark.django_db

URL = "/api/platform-admin/ai-config/summary-templates/"


def test_platform_admin_saves_and_switches_templates(client):
    User.objects.create_user(
        email="templates@rls.test",
        password=MOTHER_PASSWORD,
        first_name="Root",
        last_name="Admin",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )
    previous = AISummaryTemplate.objects.get(organization__isnull=True, is_active=True)
    _become_app_role()
    headers = _auth(client, "templates@rls.test")

    with patch("momcare_platform.core.platform_admin.api.views.check_template_coverage", return_value=[]):
        created = _send(client, "post", URL, {"name": "New", "content": "Start with her name."}, headers)
    assert created.status_code == 201, created.content[:300]
    assert created.json()["is_active"] is True

    back = _send(client, "post", f"{URL}{previous.pk}/activate/", {}, headers)
    assert back.status_code == 200, back.content[:300]
    rows = {row["id"]: row for row in _send(client, "get", URL, None, headers).json()["results"]}
    assert rows[str(previous.pk)]["is_active"] is True
    assert rows[created.json()["id"]]["is_active"] is False
    assert rows[created.json()["id"]]["created_by_name"] == "Root Admin"
