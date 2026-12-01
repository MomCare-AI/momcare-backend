"""Phase 4: mobile token mode, sign-in sessions and replay detection.

The rules these tests hold:

* ``X-Client-Type: mobile`` moves the refresh token from the cookie to the
  body (login, verify email, refresh, logout) and changes nothing else.
* Without the header the web cookie flow is exactly what it was.
* Every refresh token belongs to a session (its family). Presenting a refresh
  token that was already rotated ends the whole session (RFC 9700 4.14.2).
* Sessions are listed and revoked by their owner only; anybody else's id is 404.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from django.conf import settings
from django.core import mail
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from momcare_platform.core.patients.tests.conftest import code_from_email
from momcare_platform.core.users.models import AuthSession

pytestmark = pytest.mark.django_db

LOGIN = "/api/auth/login/"
REFRESH = "/api/auth/refresh/"
LOGOUT = "/api/auth/logout/"
ME = "/api/auth/me/"
SESSIONS = "/api/auth/sessions/"
MOBILE = {"HTTP_X_CLIENT_TYPE": "mobile"}


def post(client, url, body=None, **headers):
    return client.post(url, data=json.dumps(body or {}), content_type="application/json", **headers)


def mobile_login(client, email, password, **device):
    response = post(client, LOGIN, {"email": email, "password": password, **device}, **MOBILE)
    assert response.status_code == 200, response.content
    return response.json()


def bearer(access):
    return {"HTTP_AUTHORIZATION": f"Bearer {access}"}


# ── Mobile token mode ────────────────────────────────────────────────────────


def test_mobile_login_returns_both_tokens_in_the_body_and_sets_no_cookie(make_hospital):
    hospital = make_hospital("Mobile Login Hospital")
    client = APIClient()
    response = post(client, LOGIN, {"email": hospital.admin.email, "password": hospital.password}, **MOBILE)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"access", "refresh", "user"}
    assert body["user"]["email"] == hospital.admin.email
    assert settings.REFRESH_COOKIE_NAME not in response.cookies


def test_mobile_refresh_token_lives_thirty_days_and_records_the_device(make_hospital):
    hospital = make_hospital("Mobile Lifetime Hospital")
    body = mobile_login(
        APIClient(),
        hospital.admin.email,
        hospital.password,
        device_name="Ayesha's Pixel 7",
        platform="android",
        app_version="1.2.0",
    )
    token = RefreshToken(body["refresh"])
    lifetime = datetime.fromtimestamp(token["exp"], tz=UTC) - timezone.now()

    assert timedelta(days=29) < lifetime <= timedelta(days=30)
    session = AuthSession.objects.get(pk=token["sid"])
    assert (session.client_type, session.device_name, session.platform, session.app_version) == (
        "mobile",
        "Ayesha's Pixel 7",
        "android",
        "1.2.0",
    )


def test_mobile_refresh_takes_the_body_and_returns_a_new_rotated_pair(make_hospital):
    hospital = make_hospital("Mobile Refresh Hospital")
    client = APIClient()
    first = mobile_login(client, hospital.admin.email, hospital.password)

    response = post(client, REFRESH, {"refresh": first["refresh"]}, **MOBILE)

    assert response.status_code == 200, response.content
    body = response.json()
    assert set(body) == {"access", "refresh"}
    assert body["refresh"] != first["refresh"]
    assert settings.REFRESH_COOKIE_NAME not in response.cookies
    assert client.get(ME, **bearer(body["access"])).status_code == 200
    old, new = RefreshToken(body["refresh"]), RefreshToken(first["refresh"], verify=False)
    assert old["sid"] == new["sid"], "same session (family) after rotation"


def test_mobile_refresh_without_a_body_token_is_a_clean_400(make_hospital):
    response = post(APIClient(), REFRESH, {}, **MOBILE)
    assert response.status_code == 400


def test_the_header_never_changes_what_the_account_may_do(make_hospital, make_staff):
    """A nurse signed in through the app is still a nurse."""
    hospital = make_hospital("Mobile Permissions Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@mobileperm.test")
    client = APIClient()
    body = mobile_login(client, nurse.email, "TestPass!2026")

    # Hospital-admin-only: refused for a nurse whichever way her tokens travel.
    response = client.get("/api/organization/me/audit-log/", **bearer(body["access"]), **MOBILE)
    assert response.status_code == 403


def test_mobile_verify_email_returns_body_tokens(client):
    from momcare_platform.core.patients.tests.conftest import REGISTER, VERIFY_EMAIL  # noqa: PLC0415

    post(
        client,
        REGISTER,
        {
            "email": "app.signup@example.test",
            "password": "HerOwnPick!2026",
            "first_name": "Sana",
            "last_name": "Khan",
            "address_line1": "House 12, Street 4",
            "address_line2": "F-7",
            "city": "Islamabad",
            "state": "ICT",
            "postal_code": "44000",
            "country": "Pakistan",
        },
    )
    code = code_from_email(mail.outbox[-1])
    response = post(client, VERIFY_EMAIL, {"email": "app.signup@example.test", "code": code}, **MOBILE)

    assert response.status_code == 200, response.content
    assert {"access", "refresh", "user", "detail"} <= set(response.json())
    assert settings.REFRESH_COOKIE_NAME not in response.cookies


def test_mobile_logout_takes_the_body_token_and_ends_the_session(make_hospital):
    hospital = make_hospital("Mobile Logout Hospital")
    client = APIClient()
    body = mobile_login(client, hospital.admin.email, hospital.password)

    response = post(client, LOGOUT, {"refresh": body["refresh"]}, **bearer(body["access"]), **MOBILE)

    assert response.status_code == 200
    session = AuthSession.objects.get(pk=RefreshToken(body["refresh"], verify=False)["sid"])
    assert session.revoked_reason == AuthSession.REVOKED_LOGOUT
    assert post(client, REFRESH, {"refresh": body["refresh"]}, **MOBILE).status_code in (401, 403)
    assert client.get(ME, **bearer(body["access"])).status_code == 401, "its access token died with it"


def test_a_web_token_cannot_be_turned_into_a_mobile_one(make_hospital):
    """The cookie's 7-day token may not be refreshed into a 30-day body token
    by adding a header."""
    hospital = make_hospital("Cross Client Hospital")
    client = APIClient()
    assert post(client, LOGIN, {"email": hospital.admin.email, "password": hospital.password}).status_code == 200
    web_refresh = client.cookies[settings.REFRESH_COOKIE_NAME].value

    response = post(APIClient(), REFRESH, {"refresh": web_refresh}, **MOBILE)

    assert response.status_code in (401, 403)
    assert "refresh" not in response.json()


# ── The web cookie flow is unchanged ─────────────────────────────────────────


def test_web_login_and_refresh_are_exactly_as_before(make_hospital):
    hospital = make_hospital("Web Unchanged Hospital")
    client = APIClient()
    login = post(client, LOGIN, {"email": hospital.admin.email, "password": hospital.password})

    assert list(login.json()) == ["access", "user"]
    cookie = login.cookies[settings.REFRESH_COOKIE_NAME]
    assert cookie["httponly"] and cookie["path"] == settings.REFRESH_COOKIE_PATH

    refreshed = post(client, REFRESH)
    assert refreshed.status_code == 200
    assert list(refreshed.json()) == ["access"]
    assert refreshed.cookies[settings.REFRESH_COOKIE_NAME].value != cookie.value

    # And the web login is a session too.
    assert AuthSession.objects.filter(user=hospital.admin, client_type="web", revoked_at__isnull=True).count() == 1


def test_a_token_issued_before_sessions_existed_still_refreshes_once(make_hospital):
    """Tokens in browsers at deploy time carry no ``sid``; they refresh like
    before and their replacement starts a session."""
    from momcare_platform.core.common.jwt_auth import issue_tokens_for  # noqa: PLC0415

    hospital = make_hospital("Legacy Token Hospital")
    legacy = issue_tokens_for(hospital.admin)
    client = APIClient()
    client.cookies[settings.REFRESH_COOKIE_NAME] = str(legacy)

    response = post(client, REFRESH)

    assert response.status_code == 200
    new = RefreshToken(client.cookies[settings.REFRESH_COOKIE_NAME].value)
    assert AuthSession.objects.filter(pk=new["sid"], user=hospital.admin).exists()


# ── Replay detection ─────────────────────────────────────────────────────────


def test_a_replayed_refresh_token_kills_the_whole_session(make_hospital):
    """The core of P6. The thief and the owner both hold token #1. The owner
    refreshes (gets #2); the thief then presents #1. The server cannot tell
    which one is the owner, so the session ends: #2 stops working too, and so
    does the access token minted with it.

    Fault-injected: with ``handle_possible_replay`` in RefreshView reduced to
    a no-op, #2 keeps refreshing and this test fails."""
    hospital = make_hospital("Replay Hospital")
    client = APIClient()
    first = mobile_login(client, hospital.admin.email, hospital.password)
    second = post(client, REFRESH, {"refresh": first["refresh"]}, **MOBILE).json()

    replay = post(client, REFRESH, {"refresh": first["refresh"]}, **MOBILE)

    assert replay.status_code in (401, 403)
    session = AuthSession.objects.get(user=hospital.admin)
    assert session.revoked_reason == AuthSession.REVOKED_REPLAY
    assert post(client, REFRESH, {"refresh": second["refresh"]}, **MOBILE).status_code in (401, 403)
    assert client.get(ME, **bearer(second["access"])).status_code == 401


def test_a_replay_on_the_web_ends_the_session_too(make_hospital):
    hospital = make_hospital("Web Replay Hospital")
    client = APIClient()
    post(client, LOGIN, {"email": hospital.admin.email, "password": hospital.password})
    stolen = client.cookies[settings.REFRESH_COOKIE_NAME].value
    assert post(client, REFRESH).status_code == 200  # the owner rotates

    thief = APIClient()
    thief.cookies[settings.REFRESH_COOKIE_NAME] = stolen
    assert post(thief, REFRESH).status_code in (401, 403)

    assert post(client, REFRESH).status_code in (401, 403), "the owner's newer cookie is dead too"
    assert AuthSession.objects.get(user=hospital.admin).revoked_reason == AuthSession.REVOKED_REPLAY


def test_a_rotated_token_that_somehow_escaped_the_blacklist_is_still_a_replay(make_hospital):
    """Replay detection does not lean on the blacklist alone: the family's
    current jti decides. Fault-injected: removing the jti comparison in
    RefreshView lets the un-blacklisted old token refresh, and this fails."""
    from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken  # noqa: PLC0415

    hospital = make_hospital("Escaped Blacklist Hospital")
    client = APIClient()
    first = mobile_login(client, hospital.admin.email, hospital.password)
    post(client, REFRESH, {"refresh": first["refresh"]}, **MOBILE)
    BlacklistedToken.objects.filter(token__jti=RefreshToken(first["refresh"], verify=False)["jti"]).delete()

    replay = post(client, REFRESH, {"refresh": first["refresh"]}, **MOBILE)

    assert replay.status_code in (401, 403)
    assert AuthSession.objects.get(user=hospital.admin).revoked_reason == AuthSession.REVOKED_REPLAY


def test_another_device_is_not_affected_by_a_replay(make_hospital):
    hospital = make_hospital("Two Devices Hospital")
    client = APIClient()
    phone = mobile_login(client, hospital.admin.email, hospital.password)
    tablet = mobile_login(client, hospital.admin.email, hospital.password)
    post(client, REFRESH, {"refresh": phone["refresh"]}, **MOBILE)
    post(client, REFRESH, {"refresh": phone["refresh"]}, **MOBILE)  # replay on the phone's family

    assert post(client, REFRESH, {"refresh": tablet["refresh"]}, **MOBILE).status_code == 200


def test_a_forged_token_revokes_nothing(make_hospital):
    hospital = make_hospital("Forged Hospital")
    client = APIClient()
    body = mobile_login(client, hospital.admin.email, hospital.password)
    forged = body["refresh"][:-4] + ("AAAA" if not body["refresh"].endswith("AAAA") else "BBBB")

    assert post(client, REFRESH, {"refresh": forged}, **MOBILE).status_code in (401, 403)
    assert AuthSession.objects.get(user=hospital.admin).revoked_at is None


# ── Password change / reset revokes every session ────────────────────────────


def test_changing_the_password_signs_out_every_session(make_hospital):
    hospital = make_hospital("Password Sessions Hospital")
    client = APIClient()
    phone = mobile_login(client, hospital.admin.email, hospital.password)
    web = APIClient()
    post(web, LOGIN, {"email": hospital.admin.email, "password": hospital.password})

    response = post(
        client,
        "/api/auth/password/change/",
        {"current_password": hospital.password, "new_password": "BrandNewPick!2027"},
        **bearer(phone["access"]),
    )

    assert response.status_code == 200
    assert not AuthSession.objects.filter(user=hospital.admin, revoked_at__isnull=True).exists()
    assert set(AuthSession.objects.filter(user=hospital.admin).values_list("revoked_reason", flat=True)) == {
        AuthSession.REVOKED_PASSWORD
    }
    assert post(client, REFRESH, {"refresh": phone["refresh"]}, **MOBILE).status_code in (401, 403)
    assert post(web, REFRESH).status_code in (401, 403)


# ── My sessions ──────────────────────────────────────────────────────────────


def test_list_my_sessions_marks_the_current_one(make_hospital):
    hospital = make_hospital("List Sessions Hospital")
    client = APIClient()
    phone = mobile_login(client, hospital.admin.email, hospital.password, device_name="Phone")
    mobile_login(client, hospital.admin.email, hospital.password, device_name="Tablet")

    body = client.get(SESSIONS, **bearer(phone["access"])).json()

    assert body["count"] == 2
    current = [row for row in body["results"] if row["is_current"]]
    assert [row["device_name"] for row in current] == ["Phone"]
    assert "current_jti" not in body["results"][0]


def test_revoke_one_session(make_hospital):
    hospital = make_hospital("Revoke One Hospital")
    client = APIClient()
    phone = mobile_login(client, hospital.admin.email, hospital.password)
    tablet = mobile_login(client, hospital.admin.email, hospital.password)
    tablet_id = RefreshToken(tablet["refresh"])["sid"]

    response = post(client, f"{SESSIONS}{tablet_id}/revoke/", **bearer(phone["access"]))

    assert response.status_code == 200
    assert response.json()["session"]["revoked_reason"] == AuthSession.REVOKED_BY_USER
    assert client.get(ME, **bearer(tablet["access"])).status_code == 401
    assert post(client, REFRESH, {"refresh": tablet["refresh"]}, **MOBILE).status_code in (401, 403)
    assert client.get(ME, **bearer(phone["access"])).status_code == 200


def test_another_users_session_is_404_not_403(make_hospital):
    """Cross-user revoke. Fault-injected: with ``my_sessions`` returning
    ``AuthSession.objects.all()``, this answers 200 and revokes her session."""
    ours = make_hospital("Session Owner Hospital")
    theirs = make_hospital("Session Other Hospital")
    client = APIClient()
    mine = mobile_login(client, ours.admin.email, ours.password)
    other = mobile_login(client, theirs.admin.email, theirs.password)
    other_id = RefreshToken(other["refresh"])["sid"]

    response = post(client, f"{SESSIONS}{other_id}/revoke/", **bearer(mine["access"]))

    assert response.status_code == 404
    assert AuthSession.objects.get(pk=other_id).revoked_at is None
    listed = client.get(SESSIONS, **bearer(mine["access"])).json()
    assert other_id not in [row["id"] for row in listed["results"]]


def test_a_garbage_session_id_is_404(make_hospital):
    hospital = make_hospital("Garbage Session Hospital")
    client = APIClient()
    body = mobile_login(client, hospital.admin.email, hospital.password)
    response = post(client, f"{SESSIONS}00000000-0000-0000-0000-000000000000/revoke/", **bearer(body["access"]))
    assert response.status_code == 404


def test_sign_out_everywhere(make_hospital):
    hospital = make_hospital("Everywhere Hospital")
    client = APIClient()
    phone = mobile_login(client, hospital.admin.email, hospital.password)
    mobile_login(client, hospital.admin.email, hospital.password)

    response = post(client, f"{SESSIONS}revoke-all/", **bearer(phone["access"]))

    assert response.json()["revoked"] == 2
    assert client.get(ME, **bearer(phone["access"])).status_code == 401


def test_sign_out_everywhere_else_keeps_this_device(make_hospital):
    hospital = make_hospital("Everywhere Else Hospital")
    client = APIClient()
    phone = mobile_login(client, hospital.admin.email, hospital.password)
    tablet = mobile_login(client, hospital.admin.email, hospital.password)

    response = post(client, f"{SESSIONS}revoke-all/", {"keep_current": True}, **bearer(phone["access"]))

    assert response.json()["revoked"] == 1
    assert client.get(ME, **bearer(phone["access"])).status_code == 200
    assert client.get(ME, **bearer(tablet["access"])).status_code == 401


def test_revoked_sessions_are_listed_only_on_request(make_hospital):
    hospital = make_hospital("Revoked Listing Hospital")
    client = APIClient()
    phone = mobile_login(client, hospital.admin.email, hospital.password)
    tablet = mobile_login(client, hospital.admin.email, hospital.password)
    post(client, f"{SESSIONS}{RefreshToken(tablet['refresh'])['sid']}/revoke/", **bearer(phone["access"]))

    assert client.get(SESSIONS, **bearer(phone["access"])).json()["count"] == 1
    assert client.get(f"{SESSIONS}?include_revoked=true", **bearer(phone["access"])).json()["count"] == 2


def test_a_suspended_hospital_ends_the_session_at_refresh(make_hospital):
    from momcare_platform.core.organization.models import Organization  # noqa: PLC0415

    hospital = make_hospital("Suspended Session Hospital")
    client = APIClient()
    body = mobile_login(client, hospital.admin.email, hospital.password)
    hospital.org.status = Organization.STATUS_SUSPENDED
    hospital.org.save(update_fields=["status", "updated_at"])

    assert post(client, REFRESH, {"refresh": body["refresh"]}, **MOBILE).status_code == 403
    assert AuthSession.objects.get(user=hospital.admin).revoked_reason == AuthSession.REVOKED_ORG_ACCESS


# ── Language and app config ──────────────────────────────────────────────────


def test_language_preference_on_me(make_hospital, auth, client):
    hospital = make_hospital("Language Hospital")
    headers = auth(hospital.admin.email)

    assert client.get(ME, **headers).json()["language"] == "en"
    response = client.patch(ME, data=json.dumps({"language": "ur"}), content_type="application/json", **headers)

    assert response.status_code == 200
    assert response.json()["language"] == "ur"
    hospital.admin.refresh_from_db()
    assert hospital.admin.language == "ur"


def test_language_must_be_supported_and_nothing_else_is_editable(make_hospital, auth, client):
    hospital = make_hospital("Language Rules Hospital")
    headers = auth(hospital.admin.email)

    bad = client.patch(ME, data=json.dumps({"language": "fr"}), content_type="application/json", **headers)
    sneaky = client.patch(
        ME,
        data=json.dumps({"language": "ur", "role_code": "platform_admin"}),
        content_type="application/json",
        **headers,
    )

    assert bad.status_code == 400
    assert sneaky.status_code == 400
    hospital.admin.refresh_from_db()
    assert hospital.admin.language == "en"


def test_app_config_is_public_and_compares_versions(client, settings):
    settings.MOMCARE_APP_MIN_SUPPORTED_VERSION = "1.2.0"
    settings.MOMCARE_APP_LATEST_VERSION = "1.4.0"
    settings.MOMCARE_APP_FEATURES_ENABLED = ["sos"]

    old = client.get("/api/app/config/", HTTP_X_APP_VERSION="1.1.9").json()
    current = client.get("/api/app/config/", HTTP_X_APP_VERSION="1.4").json()
    unknown = client.get("/api/app/config/").json()

    assert old["update_required"] is True and old["update_available"] is True
    assert current["update_required"] is False and current["update_available"] is False
    assert unknown["update_required"] is None
    assert unknown["features"]["sos"] is True and unknown["features"]["band_pairing"] is False
    assert unknown["mobile_refresh_token_days"] == 30
    assert set(unknown["consent_text_versions"]) == set(settings.MOMCARE_CONSENT_TEXT_VERSIONS)
