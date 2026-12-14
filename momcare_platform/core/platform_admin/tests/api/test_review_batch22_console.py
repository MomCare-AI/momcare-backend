"""Review batch 22: the admin IP allow-list and two-factor management.

Each test failed before its fix:
- a rule changed from a stale copy wrote another admin's newer cidr back
  (and two admins could each switch off the other's rule, both passing the
  lock-out check);
- a platform-admin token from outside the allowed networks could still set
  up two-factor sign-in.
"""

from __future__ import annotations

import ipaddress

import pytest
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.platform_admin import services
from momcare_platform.core.platform_admin.models import PlatformAdminIpRule
from momcare_platform.core.platform_admin.tests.conftest import CONSOLE, post
from momcare_platform.core.users.models import AuthEvent

pytestmark = pytest.mark.django_db

OUTSIDE = "203.0.113.0/24"


def _request():
    return RequestFactory().patch("/", REMOTE_ADDR="127.0.0.1")


def test_a_rule_changed_from_a_stale_copy_keeps_the_newer_cidr(root, platform_admin):
    rule = PlatformAdminIpRule.objects.create(cidr="127.0.0.0/8", label="Office", created_by=platform_admin)
    stale = PlatformAdminIpRule.objects.get(pk=rule.pk)
    PlatformAdminIpRule.objects.filter(pk=rule.pk).update(cidr="127.0.0.0/16")  # another admin's change

    services.save_ip_rule(
        stale, data={"label": "Head office"}, by=platform_admin, confirm_lockout=False, request=_request()
    )

    rule.refresh_from_db()
    assert rule.cidr == "127.0.0.0/16" and rule.label == "Head office"


def test_every_rule_change_is_serialised(root, platform_admin):
    with CaptureQueriesContext(connection) as queries:
        services.save_ip_rule(
            None,
            data={"network": ipaddress.ip_network("127.0.0.0/8"), "label": "Office"},
            by=platform_admin,
            confirm_lockout=False,
            request=_request(),
        )
    assert any("pg_advisory_xact_lock" in q["sql"] for q in queries.captured_queries)


def test_outside_the_allow_list_two_factor_cannot_be_set_up(client, root, platform_admin):
    confirmed = post(
        client, f"{CONSOLE}/security/ip-rules/", root, {"cidr": OUTSIDE, "label": "Office", "confirm_lockout": True}
    )
    assert confirmed.status_code == 201
    refused = client.post("/api/auth/mfa/setup/", **root)
    assert refused.status_code == 403 and refused.json()["code"] == "ip_not_allowed"
    assert client.get("/api/auth/mfa/", **root).status_code == 403
    with bypass_rls():
        assert AuthEvent.objects.filter(kind="ip_refused", reason="mfa").exists()


def test_a_hospital_admin_is_untouched_by_the_admin_allow_list(client, root, make_hospital, auth):
    post(client, f"{CONSOLE}/security/ip-rules/", root, {"cidr": OUTSIDE, "label": "Office", "confirm_lockout": True})
    hospital = make_hospital("Allow List Maternity")
    assert client.post("/api/auth/mfa/setup/", **auth(hospital.admin.email)).status_code == 201
