"""Review batch 62: the admin IP allow-list holds at every token door.

Failed before the fix: a platform admin's refresh token (web 7 days, mobile 30
days, rotated) kept minting tokens from a refused address; an unreadable stored
rule switched enforcement off when it was the only one; and the two-factor step
spent a recovery code (and audited its use) before the allow-list refused.
"""

from __future__ import annotations

import pytest

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.platform_admin import ip_rules
from momcare_platform.core.platform_admin.models import PlatformAdminIpRule
from momcare_platform.core.users.models import MFARecoveryCode
from momcare_platform.core.users.tests.api.test_phase9_mfa import VERIFY, _login, admin_user, enrolled  # noqa: F401

pytestmark = pytest.mark.django_db

INSIDE = "203.0.113.7"
MOBILE = {"HTTP_X_CLIENT_TYPE": "mobile"}


def _rule(cidr: str) -> None:
    with bypass_rls():
        PlatformAdminIpRule.objects.create(cidr=cidr, label="Head office")
    ip_rules.clear_cache()


def test_refresh_from_outside_the_allow_list_is_refused(client, admin_user):  # noqa: F811
    _rule("203.0.113.0/24")
    signed_in = _login(client, REMOTE_ADDR=INSIDE, **MOBILE)
    assert signed_in.status_code == 200, signed_in.content
    refresh = signed_in.json()["refresh"]
    outside = client.post("/api/auth/refresh/", data={"refresh": refresh}, content_type="application/json", **MOBILE)
    assert outside.status_code == 403 and outside.json()["code"] == "ip_not_allowed"
    assert "access" not in outside.json()
    # Back inside, the same session goes on.
    inside = client.post(
        "/api/auth/refresh/", data={"refresh": refresh}, content_type="application/json", REMOTE_ADDR=INSIDE, **MOBILE
    )
    assert inside.status_code == 200 and "access" in inside.json()


def test_an_unreadable_rule_keeps_the_allow_list_on(client, admin_user):  # noqa: F811
    _rule("not-a-network")
    refused = _login(client)
    assert refused.status_code == 403 and refused.json()["code"] == "ip_not_allowed"


def test_a_recovery_code_is_not_spent_from_a_refused_address(client, enrolled):  # noqa: F811
    _secret, codes, _headers = enrolled
    _rule("203.0.113.0/24")
    step = _login(client, REMOTE_ADDR=INSIDE).json()
    assert step["mfa_required"] is True
    with bypass_rls():
        unused = MFARecoveryCode.objects.filter(used_at__isnull=True).count()
    outside = client.post(
        VERIFY, data={"mfa_token": step["mfa_token"], "recovery_code": codes[0]}, content_type="application/json"
    )
    assert outside.status_code == 403 and outside.json()["code"] == "ip_not_allowed"
    with bypass_rls():
        assert MFARecoveryCode.objects.filter(used_at__isnull=True).count() == unused
