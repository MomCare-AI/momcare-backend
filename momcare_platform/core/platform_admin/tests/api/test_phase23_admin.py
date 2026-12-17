"""Phase 23: the AI usage dashboard (A3), the security centre, the admin IP
allow-list and two-factor for hospital administrators (A6), and compliance and
retention in the console (A8)."""

from __future__ import annotations

import time
from datetime import timedelta
from decimal import Decimal

import pytest
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.ai.models import AIUsageEvent
from momcare_platform.core.common import retention
from momcare_platform.core.common.permissions import CanEnrolMfa
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.patients.consents import record_consent
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.platform_admin.models import PlatformAdminIpRule, PlatformAuditLog, RetentionSetting
from momcare_platform.core.platform_admin.tests.conftest import CONSOLE, post
from momcare_platform.core.users import mfa
from momcare_platform.core.users.models import AuthEvent

pytestmark = pytest.mark.django_db

LOGIN = "/api/auth/login/"


def _login(client, email, password=DEFAULT_PASSWORD, **extra):
    return client.post(LOGIN, data={"email": email, "password": password}, content_type="application/json", **extra)


def patch(client, url, headers, body):
    return client.patch(url, data=body, content_type="application/json", **headers)


def put(client, url, headers, body):
    return client.put(url, data=body, content_type="application/json", **headers)


# ── AI usage (A3) ────────────────────────────────────────────────────────────


def _event(org, feature="summary", model="google/gemini-2.5-flash-lite", **extra):
    with bypass_rls():
        return AIUsageEvent.objects.create(
            organization=org,
            feature=feature,
            model=model,
            ok=extra.pop("ok", True),
            prompt_tokens=extra.pop("prompt_tokens", 100),
            completion_tokens=extra.pop("completion_tokens", 50),
            total_tokens=extra.pop("total_tokens", 150),
            **extra,
        )


def test_ai_usage_sums_the_reported_cost_only_and_counts_the_rest(client, root, make_hospital):
    a = make_hospital("Ai Usage A")
    b = make_hospital("Ai Usage B")
    _event(a.org, cost=Decimal("0.0010"), latency_ms=400)
    _event(a.org, cost=Decimal("0.0030"), latency_ms=800)
    _event(a.org, feature="care_plan", ok=False, latency_ms=1200)
    _event(b.org, feature="meal_photo")  # no cost reported
    _event(None, feature="template_enhance", cost=Decimal("0.0005"))

    body = client.get(f"{CONSOLE}/ai-usage/?group_by=organization", **root).json()
    assert body["totals"]["calls"] == 5 and body["totals"]["failures"] == 1
    assert body["totals"]["cost_usd"] == "0.00450000"
    assert body["totals"]["calls_with_cost"] == 3 and body["totals"]["calls_without_cost"] == 2
    groups = {group["label"]: group for group in body["groups"]}
    assert groups["Ai Usage A"]["calls"] == 3 and groups["Ai Usage A"]["latency_ms_p50"] == 800
    # Nothing reported for B: null, never 0, never an estimate.
    assert groups["Ai Usage B"]["cost_usd"] is None and groups["Ai Usage B"]["calls_without_cost"] == 1
    assert groups["Platform-side (no hospital)"]["key"] is None

    by_feature = client.get(f"{CONSOLE}/ai-usage/?group_by=feature&organization={a.org.pk}", **root).json()
    assert {g["key"]: g["calls"] for g in by_feature["groups"]} == {"care_plan": 1, "summary": 2}
    platform = client.get(f"{CONSOLE}/ai-usage/?organization=platform", **root).json()
    assert platform["totals"]["calls"] == 1
    by_day = client.get(f"{CONSOLE}/ai-usage/?group_by=day", **root).json()
    assert [g["key"] for g in by_day["groups"]] == [timezone.now().date().isoformat()]
    assert client.get(f"{CONSOLE}/ai-usage/?group_by=model&feature=meal_photo", **root).json()["totals"]["calls"] == 1


def test_ai_usage_holds_no_prompt_answer_or_email(client, root, make_hospital):
    hospital = make_hospital("Ai Keys")
    _event(hospital.org, cost=Decimal("0.001"))
    text = client.get(f"{CONSOLE}/ai-usage/?group_by=organization", **root).content.decode()
    for word in ('"prompt"', '"output"', '"content"', '"messages"', "@"):
        assert word not in text


def test_the_ai_dashboard_costs_the_same_queries_for_any_volume(client, root, make_hospital):
    hospital = make_hospital("Ai Volume")
    _event(hospital.org)
    with CaptureQueriesContext(connection) as few:
        client.get(f"{CONSOLE}/ai-usage/?group_by=organization", **root)
    for index in range(15):
        _event(make_hospital(f"Ai Volume {index}").org if index % 5 == 0 else hospital.org, feature="care_plan")
    with CaptureQueriesContext(connection) as many:
        client.get(f"{CONSOLE}/ai-usage/?group_by=organization", **root)
    assert len(many.captured_queries) == len(few.captured_queries)


@pytest.mark.parametrize(
    "query",
    [
        "from=2026-02-30",
        "from=2025-01-01&to=2026-12-01",
        f"to={(timezone.now().date() + timedelta(days=2)).isoformat()}",
        "group_by=patient",
        "organization=not-an-id",
    ],
)
def test_ai_usage_refuses_a_bad_window_or_grouping(client, root, query):
    assert client.get(f"{CONSOLE}/ai-usage/?{query}", **root).status_code == 400


def test_only_the_platform_admin_sees_the_new_console_screens(client, make_hospital, auth):
    hospital = make_hospital("Not Console")
    headers = auth(hospital.admin.email)
    for url in (
        "/ai-usage/",
        "/security/overview/",
        "/security/auth-events/",
        "/security/ip-rules/",
        "/compliance/consents/",
        "/retention/",
        "/activity/export/",
    ):
        assert client.get(f"{CONSOLE}{url}", **headers).status_code == 403, url
        assert client.get(f"{CONSOLE}{url}").status_code == 401, url


# ── The security centre (A6) ─────────────────────────────────────────────────


def test_the_security_overview_counts_without_naming_an_address(client, root, make_hospital, make_staff):
    hospital = make_hospital("Targeted Maternity")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "targeted.nurse@targeted.test")
    for _ in range(3):
        assert _login(client, nurse.email, "wrong-password").status_code == 401
    assert _login(client, "nobody-here@unknown.test", "wrong-password").status_code == 401
    assert _login(client, "nobody-else@unknown.test", "wrong-password").status_code == 401
    response = client.get(f"{CONSOLE}/security/overview/", **root)
    assert response.status_code == 200
    body = response.json()
    assert body["totals"]["login_failed"] == 5
    today = next(row for row in body["failed_sign_ins_per_day"] if row["day"] == timezone.now().date().isoformat())
    assert today["login_failed"] == 5
    top = body["most_targeted_accounts"][0]
    assert top["user_id"] == str(nurse.pk) and top["failed_sign_ins"] == 3 and top["role"] == "nurse"
    assert top["organization_name"] == "Targeted Maternity"
    assert body["unknown_address_attempts"] == {"events": 2, "distinct_addresses": 2}
    assert body["active_sessions"]["platform"]["web"] >= 1
    roles = {row["role"]: row for row in body["mfa"]["by_role"]}
    assert roles["platform_admin"]["active_accounts"] == 1 and roles["hospital_admin"]["enrolment_open"] is True
    assert body["ip_allowlist"]["enforced"] is False
    text = response.content.decode()
    assert "@" not in text
    with bypass_rls():
        hashes = set(AuthEvent.objects.exclude(email_hash="").values_list("email_hash", flat=True))
    assert hashes and not any(value in text for value in hashes)


def test_the_security_overview_costs_the_same_queries_for_any_volume(client, root):
    with CaptureQueriesContext(connection) as few:
        client.get(f"{CONSOLE}/security/overview/", **root)
    for index in range(10):
        _login(client, f"spray-{index}@unknown.test", "wrong")
    with CaptureQueriesContext(connection) as many:
        client.get(f"{CONSOLE}/security/overview/", **root)
    assert len(many.captured_queries) == len(few.captured_queries)


def test_auth_events_list_filters_and_never_shows_a_hash(client, root, make_hospital):
    hospital = make_hospital("Events Maternity")
    _login(client, hospital.admin.email, "wrong")
    body = client.get(f"{CONSOLE}/security/auth-events/?kind=login_failed&user={hospital.admin.pk}", **root).json()
    assert body["count"] == 1
    row = body["results"][0]
    assert row["kind"] == "login_failed" and row["reason"] == "invalid_credentials"
    assert row["ip_prefix"] == "127.0.0.0/24"
    assert "email_hash" not in row and "email" not in row


# ── The admin IP allow-list (A6) ─────────────────────────────────────────────

OUTSIDE = "203.0.113.0/24"  # TEST-NET-3: never the test client's 127.0.0.1


def test_a_rule_that_shuts_out_the_caller_needs_confirm_lockout(client, root, platform_admin):
    response = post(client, f"{CONSOLE}/security/ip-rules/", root, {"cidr": OUTSIDE, "label": "Head office"})
    assert response.status_code == 409
    assert response.json()["code"] == "confirm_lockout_required"
    assert response.json()["your_address"] == "127.0.0.1"
    assert not PlatformAdminIpRule.objects.exists()
    # An inactive rule shuts nobody out.
    inactive = post(
        client, f"{CONSOLE}/security/ip-rules/", root, {"cidr": OUTSIDE, "label": "Head office", "is_active": False}
    )
    assert inactive.status_code == 201
    assert inactive.json()["status"]["enforced"] is False
    # The caller's own network is fine.
    own = post(client, f"{CONSOLE}/security/ip-rules/", root, {"cidr": "127.0.0.0/8", "label": "This office"})
    assert own.status_code == 201 and own.json()["status"] == {
        "enforced": True,
        "active_rules": 1,
        "break_glass": False,
        "your_address": "127.0.0.1",
        "you_are_allowed": True,
    }
    assert client.get(f"{CONSOLE}/overview/", **root).status_code == 200
    # Switching that rule off while the outside one is on would shut the caller out.
    patch(client, f"{CONSOLE}/security/ip-rules/{inactive.json()['id']}/", root, {"is_active": True})
    refused = patch(client, f"{CONSOLE}/security/ip-rules/{own.json()['id']}/", root, {"is_active": False})
    assert refused.status_code == 409
    assert set(PlatformAuditLog.objects.filter(target_type="ip_rule").values_list("action", flat=True)) == {
        "ip_rule.created",
        "ip_rule.updated",
    }


def test_outside_the_allow_list_the_platform_admin_is_refused_everywhere(
    client, root, platform_admin, make_hospital, auth
):
    confirmed = post(
        client,
        f"{CONSOLE}/security/ip-rules/",
        root,
        {"cidr": OUTSIDE, "label": "Head office", "confirm_lockout": True},
    )
    assert confirmed.status_code == 201
    # A token taken before is no use now.
    refused = client.get(f"{CONSOLE}/overview/", **root)
    assert refused.status_code == 403 and refused.json()["code"] == "ip_not_allowed"
    # No new token either.
    login = _login(client, platform_admin.email)
    assert login.status_code == 403 and login.json()["code"] == "ip_not_allowed"
    assert "access" not in login.json()
    # The admin site is closed to this network, signed in or not.
    assert client.get("/admin/login/").status_code == 403
    # From inside the allowed network, the admin works.
    inside = _login(client, platform_admin.email, REMOTE_ADDR="203.0.113.7")
    assert inside.status_code == 200
    headers = {"HTTP_AUTHORIZATION": f"Bearer {inside.json()['access']}", "REMOTE_ADDR": "203.0.113.7"}
    assert client.get(f"{CONSOLE}/overview/", **headers).status_code == 200
    # Hospital accounts are not affected.
    hospital = make_hospital("Unaffected Maternity")
    assert client.get("/api/organization/me/", **auth(hospital.admin.email)).status_code == 200
    with bypass_rls():
        refusals = list(AuthEvent.objects.filter(kind="ip_refused").values_list("reason", flat=True))
    assert sorted(refusals) == ["admin_site", "console", "sign_in"]


def test_break_glass_switches_enforcement_off(client, root, platform_admin, settings):
    post(client, f"{CONSOLE}/security/ip-rules/", root, {"cidr": OUTSIDE, "label": "Office", "confirm_lockout": True})
    assert _login(client, platform_admin.email).status_code == 403
    settings.MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_DISABLED = True
    login = _login(client, platform_admin.email)
    assert login.status_code == 200
    headers = {"HTTP_AUTHORIZATION": f"Bearer {login.json()['access']}"}
    status = client.get(f"{CONSOLE}/security/ip-rules/", **headers).json()["status"]
    assert status["break_glass"] is True and status["enforced"] is False and status["you_are_allowed"] is True


def test_a_rule_must_be_a_network_with_its_host_bits_zero(client, root):
    for cidr in ("10.0.0.5/24", "not-an-ip", "300.1.1.1/32"):
        response = post(client, f"{CONSOLE}/security/ip-rules/", root, {"cidr": cidr, "label": "x"})
        assert response.status_code == 400 and "cidr" in response.json()


# ── Two-factor for hospital administrators (A6, opt-in) ──────────────────────


def test_a_hospital_admin_can_turn_on_two_factor_and_sign_in_with_it(client, make_hospital):
    hospital = make_hospital("Mfa Maternity")
    headers = {"HTTP_AUTHORIZATION": f"Bearer {_login(client, hospital.admin.email).json()['access']}"}
    setup = client.post("/api/auth/mfa/setup/", **headers)
    assert setup.status_code == 201
    secret = setup.json()["secret"]
    confirm = post(
        client,
        "/api/auth/mfa/confirm/",
        headers,
        {"password": DEFAULT_PASSWORD, "code": mfa.code_at(secret, time.time() - 30)},
    )
    assert confirm.status_code == 200
    status = client.get("/api/auth/mfa/", **headers).json()
    assert status["enabled"] is True and status["required"] is False
    step = _login(client, hospital.admin.email).json()
    assert step["mfa_required"] is True and "access" not in step
    verified = post(
        client, "/api/auth/mfa/verify/", {}, {"mfa_token": step["mfa_token"], "code": mfa.code_at(secret, time.time())}
    )
    assert verified.status_code == 200 and "access" in verified.json()
    with bypass_rls():
        assert AuthEvent.objects.filter(kind="mfa_enabled", user=hospital.admin).count() == 1
    # Not a platform-team action: nothing in the platform audit log.
    assert not PlatformAuditLog.objects.filter(actor=hospital.admin).exists()


def test_the_platform_mfa_requirement_does_not_bind_a_hospital_admin(client, make_hospital, settings):
    settings.MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED = True
    hospital = make_hospital("Optional Mfa Maternity")
    headers = {"HTTP_AUTHORIZATION": f"Bearer {_login(client, hospital.admin.email).json()['access']}"}
    secret = client.post("/api/auth/mfa/setup/", **headers).json()["secret"]
    post(
        client,
        "/api/auth/mfa/confirm/",
        headers,
        {"password": DEFAULT_PASSWORD, "code": mfa.code_at(secret, time.time() - 30)},
    )
    assert client.get("/api/auth/mfa/", **headers).json()["required"] is False
    off = post(
        client,
        "/api/auth/mfa/disable/",
        headers,
        {"password": DEFAULT_PASSWORD, "code": mfa.code_at(secret, time.time())},
    )
    assert off.status_code == 200 and off.json()["enabled"] is False
    with bypass_rls():
        assert AuthEvent.objects.filter(kind="mfa_disabled", user=hospital.admin).exists()


def test_two_factor_enrolment_is_open_to_exactly_the_three_administrator_roles():
    assert CanEnrolMfa.allowed_roles == {
        settings.ROLE_PLATFORM_ADMIN,
        settings.ROLE_HOSPITAL_ADMIN,
        settings.ROLE_NGO_ADMIN,
    }
    assert mfa.ENROLMENT_ROLES == CanEnrolMfa.allowed_roles


# ── Compliance and retention (A8) ────────────────────────────────────────────


def test_consent_compliance_is_counts_only(client, root, make_hospital):
    hospital = make_hospital("Consent Counts")
    patient = onboard_patient(
        organization=hospital.org, patient_data={"first_name": "Mahnoor", "last_name": "Iqbal"}, schedule_summary=False
    )
    record_consent(
        purpose="document_storage", status="granted", recorded_by=hospital.admin, recorded_via="staff", patient=patient
    )
    record_consent(
        purpose="family_alerts", status="withdrawn", recorded_by=hospital.admin, recorded_via="staff", patient=patient
    )
    response = client.get(f"{CONSOLE}/compliance/consents/", **root)
    rows = {row["purpose"]: row for row in response.json()["purposes"]}
    assert rows["document_storage"]["granted"] == 1 and rows["family_alerts"]["withdrawn"] == 1
    scoped = client.get(f"{CONSOLE}/compliance/consents/?organization={hospital.org.pk}", **root).json()
    assert scoped["scope"] == "hospital" and scoped["purposes"][0]["recorded_before_enrolment"] is None
    text = response.content.decode() + str(scoped)
    assert "Mahnoor" not in text and str(patient.pk) not in text and '"patient' not in text


def test_the_activity_log_exports_as_a_formula_safe_csv_behind_a_signed_link(client, root, make_hospital):
    hospital = make_hospital("Export Maternity")
    post(client, f"{CONSOLE}/hospitals/{hospital.org.pk}/suspend/", root, {"note": '=HYPERLINK("x")'})
    response = client.get(f"{CONSOLE}/activity/export/?action=hospital", **root)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["rows"] == 1 and body["truncated"] is False
    download = client.get(body["download"]["url"])
    assert download.status_code == 200
    assert download["Content-Disposition"].startswith("attachment;")
    text = b"".join(download.streaming_content).decode("utf-8-sig")
    assert "hospital.suspend" in text
    assert "'=HYPERLINK" in text
    assert PlatformAuditLog.objects.filter(action="activity.exported").count() == 1


def test_retention_changes_only_operational_periods_inside_their_bounds(client, root, platform_admin):
    rows = {row["key"]: row for row in client.get(f"{CONSOLE}/retention/", **root).json()["results"]}
    assert rows["clinical_records"]["editable"] is False and rows["clinical_records"]["value"] is None
    assert rows["auth_events"]["value"] == 90 and rows["auth_events"]["source"] == "environment"
    assert put(client, f"{CONSOLE}/retention/clinical_records/", root, {"value": 30, "reason": "x"}).status_code == 400
    assert (
        put(client, f"{CONSOLE}/retention/unattached_uploads/", root, {"value": 48, "reason": "x"}).status_code == 400
    )
    too_short = put(client, f"{CONSOLE}/retention/auth_events/", root, {"value": 7, "reason": "Less history"})
    assert too_short.status_code == 400 and too_short.json()["code"] == "out_of_bounds"
    assert put(client, f"{CONSOLE}/retention/auth_events/", root, {"value": 60}).status_code == 400
    assert put(client, f"{CONSOLE}/retention/nothing/", root, {"value": 60, "reason": "x"}).status_code == 404
    changed = put(client, f"{CONSOLE}/retention/auth_events/", root, {"value": 45, "reason": "Data minimisation"})
    assert changed.status_code == 200 and changed.json()["value"] == 45 and changed.json()["source"] == "console"
    assert retention.effective("auth_events") == 45
    # The prune reads the effective value.
    import io  # noqa: PLC0415

    from django.core.management import call_command  # noqa: PLC0415

    out = io.StringIO()
    call_command("prune_auth_events", "--dry-run", stdout=out)
    assert "older than 45 days" in out.getvalue()
    reset = put(client, f"{CONSOLE}/retention/auth_events/", root, {"value": None, "reason": "Back to default"})
    assert reset.json()["value"] == 90 and not RetentionSetting.objects.exists()
    assert list(
        PlatformAuditLog.objects.filter(target_type="retention")
        .order_by("created_at")
        .values_list("action", flat=True)
    ) == ["retention.changed", "retention.reset"]


@pytest.mark.parametrize("path", ["/ai-usage/", "/security/auth-events/"])
def test_a_dashboard_window_ending_in_year_one_is_a_400(client, root, path):
    """to=0001-01-10 overflowed the default 30-day window (500)."""
    response = client.get(f"{CONSOLE}{path}?to=0001-01-10", **root)
    assert response.status_code == 400, response.content
