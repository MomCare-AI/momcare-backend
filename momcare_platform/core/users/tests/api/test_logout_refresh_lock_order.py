"""Logout and token refresh must take their locks in the same order.

Refresh locks the session row and then blacklists the old token. Logout used
to blacklist first and then update the session, so a logout and a refresh at
the same instant each held what the other wanted and Postgres answered one
with "deadlock detected": a 500 on ``POST /api/auth/logout/`` (19 Dec 2026).

A real two-connection deadlock cannot be forced to repeat, so these tests hold
the order itself: in the statements a request sends, the session row's
``FOR UPDATE`` comes before the first write to the token blacklist.
"""

from __future__ import annotations

import json

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

pytestmark = pytest.mark.django_db

LOGIN = "/api/auth/login/"
LOGOUT = "/api/auth/logout/"
MOBILE = {"HTTP_X_CLIENT_TYPE": "mobile"}
SESSION_LOCK = "users_authsession"
BLACKLIST_WRITE = 'INSERT INTO "token_blacklist_blacklistedtoken"'


def _post(client, url, body=None, **headers):
    return client.post(url, data=json.dumps(body or {}), content_type="application/json", **headers)


def _first_index(statements, test):
    for index, sql in enumerate(statements):
        if test(sql):
            return index
    return None


def _order_of(queries):
    statements = [q["sql"] for q in queries]
    lock = _first_index(statements, lambda s: "FOR UPDATE" in s and SESSION_LOCK in s)
    blacklist = _first_index(statements, lambda s: s.startswith(BLACKLIST_WRITE))
    return lock, blacklist


def _signed_in(make_hospital, name):
    hospital = make_hospital(name)
    client = APIClient()
    response = _post(client, LOGIN, {"email": hospital.admin.email, "password": hospital.password}, **MOBILE)
    assert response.status_code == 200, response.content
    body = response.json()
    return client, body["access"], body["refresh"]


def test_mobile_logout_locks_the_session_before_blacklisting_the_token(make_hospital):
    client, access, refresh = _signed_in(make_hospital, "Lock Order Mobile Hospital")

    with CaptureQueriesContext(connection) as captured:
        response = _post(client, LOGOUT, {"refresh": refresh}, HTTP_AUTHORIZATION=f"Bearer {access}", **MOBILE)

    assert response.status_code == 200, response.content
    lock, blacklist = _order_of(captured.captured_queries)
    assert lock is not None, "logout never locked the session row"
    assert blacklist is not None, "logout never blacklisted the token"
    assert lock < blacklist, "logout blacklisted the token before locking the session (deadlocks with a refresh)"


def test_web_logout_locks_the_session_before_blacklisting_the_cookie_token(make_hospital):
    hospital = make_hospital("Lock Order Web Hospital")
    client = APIClient()
    response = _post(client, LOGIN, {"email": hospital.admin.email, "password": hospital.password})
    assert response.status_code == 200, response.content
    access = response.json()["access"]
    assert client.cookies.get("refresh_token") or client.cookies.keys(), "web login set no refresh cookie"

    with CaptureQueriesContext(connection) as captured:
        out = _post(client, LOGOUT, HTTP_AUTHORIZATION=f"Bearer {access}")

    assert out.status_code == 200, out.content
    lock, blacklist = _order_of(captured.captured_queries)
    assert lock is not None
    assert blacklist is not None
    assert lock < blacklist, "web logout blacklisted the cookie's token before locking the session"
