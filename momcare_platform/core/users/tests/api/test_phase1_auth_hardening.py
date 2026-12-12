"""Phase 1 auth hardening: rate limits that actually apply, a suspended
hospital locked out at once, staff-only routes closed to patients, and the
staff invitation's own lifetime and resend."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core import mail
from rest_framework.test import APIClient

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.organization.models import Organization
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.staff.models import Staff
from momcare_platform.core.users.models import Role, User
from momcare_platform.core.users.tokens import staff_invite_token_generator

pytestmark = pytest.mark.django_db

LOGIN = "/api/auth/login/"
REFRESH = "/api/auth/refresh/"


def post(client, url, body, headers=None):
    return client.post(url, data=json.dumps(body), content_type="application/json", **(headers or {}))


# ── Rate limits ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "url",
    [
        "/api/auth/forgot-password/",
        "/api/auth/patient/resend-verification/",
        "/api/auth/patient/verify-email/",
        "/api/auth/reset-password/",
        "/api/auth/verify-reset-token/",
        "/api/auth/patient/register/",
        "/api/organization/onboard/",
    ],
)
def test_auth_sensitive_endpoints_are_rate_limited_per_ip(client, url):
    """``throttle_scope = "auth_sensitive"`` did nothing before Phase 1: the
    view never listed ScopedRateThrottle. Fault-injected: removing
    ``throttle_classes = AUTH_THROTTLES`` from a view makes this fail."""
    with patch("rest_framework.throttling.ScopedRateThrottle.THROTTLE_RATES", {"auth_sensitive": "3/min"}):
        statuses = [post(client, url, {"email": "someone@example.test"}).status_code for _ in range(4)]

    assert statuses[-1] == 429, statuses
    assert 429 not in statuses[:3]


def test_refresh_is_limited_per_ip_by_its_own_scope(make_hospital):
    """Refresh has its own ``auth_refresh`` limit. Fault-injected: removing
    ``throttle_classes`` from ``RefreshView`` puts it back on the default
    classes, which know nothing of this scope, so the fourth refresh succeeds
    and this fails."""
    hospital = make_hospital("Refresh Limit Hospital")
    api = APIClient()
    assert post(api, LOGIN, {"email": hospital.admin.email, "password": hospital.password}).status_code == 200

    with patch("rest_framework.throttling.ScopedRateThrottle.THROTTLE_RATES", {"auth_refresh": "3/min"}):
        statuses = [post(api, REFRESH, {}).status_code for _ in range(4)]

    assert statuses == [200, 200, 200, 429], statuses


def test_refresh_is_not_held_to_the_anonymous_daily_allowance(make_hospital):
    """Every page load refreshes once, and a hospital's staff share one
    address, so the default anonymous allowance (100 a day per address) locked
    a whole hospital out of reloading for hours (a real 429, "Expected
    available in 21327 seconds", seen on the live site). Fault-injected: with
    the default throttle classes back on ``RefreshView`` the third refresh
    answers 429 under a 2/day allowance and this fails."""
    hospital = make_hospital("Refresh Anon Hospital")
    api = APIClient()
    assert post(api, LOGIN, {"email": hospital.admin.email, "password": hospital.password}).status_code == 200

    with patch("rest_framework.throttling.AnonRateThrottle.THROTTLE_RATES", {"anon": "2/day"}):
        statuses = [post(api, REFRESH, {}).status_code for _ in range(5)]

    assert statuses == [200] * 5, statuses


def test_login_locks_one_account_after_repeated_failures_from_anywhere(make_hospital, settings):
    """Per-email, not per-IP: a guess spread over many addresses still counts.
    Each attempt comes from a different client IP here."""
    settings.LOGIN_FAILURE_LIMIT = 3
    hospital = make_hospital("Lockout Hospital")

    statuses = []
    for n in range(4):
        api = APIClient(REMOTE_ADDR=f"10.0.0.{n + 1}")
        statuses.append(post(api, LOGIN, {"email": hospital.admin.email, "password": "wrong"}).status_code)
    right_password = post(
        APIClient(REMOTE_ADDR="10.0.0.9"), LOGIN, {"email": hospital.admin.email, "password": hospital.password}
    )

    assert statuses == [401, 401, 401, 429]
    assert right_password.status_code == 429, "locked even with the right password, until the window passes"
    assert "Retry-After" in right_password


def test_a_successful_login_does_not_use_up_the_failure_budget(client, make_hospital, settings):
    settings.LOGIN_FAILURE_LIMIT = 2
    hospital = make_hospital("Budget Hospital")

    for _ in range(3):
        assert post(client, LOGIN, {"email": hospital.admin.email, "password": hospital.password}).status_code == 200
    post(client, LOGIN, {"email": hospital.admin.email, "password": "wrong"})

    assert post(client, LOGIN, {"email": hospital.admin.email, "password": hospital.password}).status_code == 200


def test_an_unknown_address_is_limited_the_same_way(client, settings):
    """No difference between "no such account" and "wrong password"."""
    settings.LOGIN_FAILURE_LIMIT = 2
    statuses = [post(client, LOGIN, {"email": "nobody@example.test", "password": "x"}).status_code for _ in range(3)]
    assert statuses == [401, 401, 429]


# ── A suspended hospital is locked out at once ───────────────────────────────


def _suspend(org):
    org.status = Organization.STATUS_SUSPENDED
    org.save(update_fields=["status", "updated_at"])


def test_a_suspended_hospital_cannot_refresh(make_hospital):
    hospital = make_hospital("Suspended Refresh Hospital")
    api = APIClient()
    assert post(api, LOGIN, {"email": hospital.admin.email, "password": hospital.password}).status_code == 200

    _suspend(hospital.org)
    response = post(api, REFRESH, {})

    assert response.status_code == 403
    assert response.json()["org_status"] == Organization.STATUS_SUSPENDED
    assert "access" not in response.json()


def test_a_suspended_hospital_is_refused_on_its_very_next_request(client, make_hospital, auth):
    hospital = make_hospital("Suspended Request Hospital")
    headers = auth(hospital.admin.email)
    assert client.get("/api/staff/", **headers).status_code == 200

    _suspend(hospital.org)
    response = client.get("/api/staff/", **headers)

    assert response.status_code == 401
    assert response.json()["org_status"] == Organization.STATUS_SUSPENDED


def test_the_status_check_is_cached_but_a_save_clears_it(client, make_hospital, auth, django_assert_num_queries):
    """A status change through the ORM's queryset.update() skips the save
    signal; the cache then bounds the staleness (ORG_STATUS_CACHE_SECONDS)."""
    hospital = make_hospital("Cached Status Hospital")
    headers = auth(hospital.admin.email)
    client.get("/api/auth/me/", **headers)

    with bypass_rls():
        Organization.objects.filter(pk=hospital.org.pk).update(status=Organization.STATUS_SUSPENDED)
    assert client.get("/api/auth/me/", **headers).status_code == 200, "cached: still allowed for a few seconds"

    hospital.org.refresh_from_db()
    hospital.org.save(update_fields=["updated_at"])
    assert client.get("/api/auth/me/", **headers).status_code == 401


# ── Staff routes are for staff ───────────────────────────────────────────────


@pytest.fixture
def onboarded_patient_headers(client, make_hospital):
    hospital = make_hospital("Patient Reader Hospital")
    user = User.objects.create_user(
        email="mother@example.test",
        password="MotherPass!2026",
        first_name="Ayesha",
        last_name="Bibi",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
    )
    patient = onboard_patient(organization=hospital.org, patient_data={"first_name": "Ayesha", "last_name": "Bibi"})
    patient.user = user
    patient.save(update_fields=["user"])
    user.organization = hospital.org
    user.save(update_fields=["organization", "updated_at"])
    response = post(client, LOGIN, {"email": user.email, "password": "MotherPass!2026"})
    assert response.status_code == 200, response.content
    return hospital, {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}


@pytest.mark.parametrize("path", ["/api/staff/", "/api/secondary-providers/"])
def test_a_patient_gets_404_on_staff_routes(client, onboarded_patient_headers, path):
    _hospital, headers = onboarded_patient_headers
    assert client.get(path, **headers).status_code == 404


def test_a_patient_gets_404_on_a_staff_profile(client, onboarded_patient_headers):
    hospital, headers = onboarded_patient_headers
    staff = Staff.objects.create(user=hospital.admin, employee_id="PRH-0001")
    assert client.get(f"/api/staff/{staff.id}/", **headers).status_code == 404


# ── Invitations ──────────────────────────────────────────────────────────────


def _invite(client, headers, email="new.nurse@example.test"):
    return post(
        client,
        "/api/staff/",
        {"email": email, "first_name": "Nadia", "last_name": "Khan", "role_code": settings.ROLE_HOSPITAL_ADMIN},
        headers,
    )


def test_staff_create_reports_whether_the_email_went(client, make_hospital, auth):
    hospital = make_hospital("Email Sent Hospital")
    headers = auth(hospital.admin.email)

    sent = _invite(client, headers)
    with patch("momcare_platform.core.common.mail.send_mail", side_effect=OSError("smtp down")):  # noqa: E501
        failed = _invite(client, headers, email="second@example.test")

    assert sent.status_code == 201 and sent.json()["email_sent"] is True
    assert failed.status_code == 201 and failed.json()["email_sent"] is False


def test_the_invitation_email_states_the_real_lifetime(client, make_hospital, auth):
    hospital = make_hospital("Lifetime Hospital")
    _invite(client, auth(hospital.admin.email))
    assert f"expires after {settings.STAFF_INVITE_TIMEOUT // 3600} hours" in mail.outbox[-1].body


def _link_parts(body):
    found = re.search(r"/reset-password/([^/\s]+)/([^/\s]+)", body)
    assert found
    return found.group(1), found.group(2)


def test_an_invitation_link_outlives_the_one_hour_reset_window(client, make_hospital, auth):
    hospital = make_hospital("Invite Window Hospital")
    _invite(client, auth(hospital.admin.email))
    uid, token = _link_parts(mail.outbox[-1].body)
    user = User.objects.get(email="new.nurse@example.test")

    two_days_later = staff_invite_token_generator._now() + timedelta(hours=48)
    with patch.object(type(staff_invite_token_generator), "_now", return_value=two_days_later):
        response = post(client, "/api/auth/verify-reset-token/", {"uid": uid, "token": token})
    assert response.status_code == 200, response.content

    four_days_later = staff_invite_token_generator._now() + timedelta(hours=73)
    with patch.object(type(staff_invite_token_generator), "_now", return_value=four_days_later):
        expired = post(client, "/api/auth/verify-reset-token/", {"uid": uid, "token": token})
    assert expired.status_code == 400
    assert user.requires_password_reset


def test_an_invitation_token_is_not_accepted_once_the_account_is_active(client, make_hospital, auth):
    hospital = make_hospital("Invite Active Hospital")
    token = staff_invite_token_generator.make_token(hospital.admin)
    from django.utils.encoding import force_bytes  # noqa: PLC0415
    from django.utils.http import urlsafe_base64_encode  # noqa: PLC0415

    uid = urlsafe_base64_encode(force_bytes(hospital.admin.pk))
    response = post(client, "/api/auth/verify-reset-token/", {"uid": uid, "token": token})
    assert response.status_code == 400, "an activated account only takes the 1-hour reset token"


def test_resend_invite(client, make_hospital, auth):
    hospital = make_hospital("Resend Hospital")
    headers = auth(hospital.admin.email)
    staff_id = _invite(client, headers).json()["id"]
    before = len(mail.outbox)

    response = post(client, f"/api/staff/{staff_id}/resend-invite/", {}, headers)

    assert response.status_code == 200, response.content
    assert response.json()["email_sent"] is True
    assert response.json()["expires_in_hours"] == 72
    assert len(mail.outbox) == before + 1


def test_resend_invite_refuses_an_activated_account_and_other_hospitals(client, make_hospital, auth):
    hospital = make_hospital("Resend Rules Hospital")
    other = make_hospital("Resend Other Hospital")
    headers = auth(hospital.admin.email)
    staff_id = _invite(client, headers).json()["id"]
    own = Staff.objects.create(user=hospital.admin, employee_id="RRH-9999")

    activated = post(client, f"/api/staff/{own.id}/resend-invite/", {}, headers)
    cross_tenant = post(client, f"/api/staff/{staff_id}/resend-invite/", {}, auth(other.admin.email))

    assert activated.status_code == 400
    assert cross_tenant.status_code == 404


def test_patient_lookup_does_not_change(onboarded_patient_headers):
    """Sanity: the fixture really produced an onboarded patient account."""
    hospital, _ = onboarded_patient_headers
    assert Patient.objects.filter(organization=hospital.org, user__isnull=False).exists()


def test_login_is_not_held_to_the_anonymous_daily_allowance(make_hospital):
    """A hospital signs in from one NAT address: the default anonymous allowance
    (100 a day) locked it out until the next day, as it once did refresh."""
    hospital = make_hospital("Login Anon Hospital")
    api = APIClient()

    with patch("rest_framework.throttling.AnonRateThrottle.THROTTLE_RATES", {"anon": "2/day"}):
        statuses = [
            post(api, LOGIN, {"email": hospital.admin.email, "password": hospital.password}).status_code
            for _ in range(4)
        ]

    assert statuses == [200] * 4, statuses
