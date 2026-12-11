"""A browser on an allowed origin may send the app's own headers (11 Dec 2026).

A Flutter web build sends X-Client-Type (Phase 4 token mode), X-App-Version and,
for a band upload, Content-Encoding. The browser asks first (a preflight); a header
missing from the answer blocks the request. Headers only: the allowed origins and
the web portal's cookie flow are unchanged.
"""

import pytest

pytestmark = pytest.mark.django_db

LOGIN = "/api/auth/login/"


def preflight(client, origin, headers):
    return client.options(
        LOGIN,
        HTTP_ORIGIN=origin,
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS=headers,
    )


@pytest.mark.parametrize("header", ["x-client-type", "x-app-version", "content-encoding"])
def test_an_allowed_origin_may_send_the_apps_headers(client, settings, header):
    settings.CORS_ALLOWED_ORIGINS = ["http://localhost:3000"]
    response = preflight(client, "http://localhost:3000", f"content-type, {header}")
    assert response.status_code == 200
    allowed = {h.strip().lower() for h in response["Access-Control-Allow-Headers"].split(",")}
    assert header in allowed
    assert response["Access-Control-Allow-Origin"] == "http://localhost:3000"


def test_another_origin_is_still_refused(client, settings):
    settings.CORS_ALLOWED_ORIGINS = ["http://localhost:3000"]
    response = preflight(client, "https://elsewhere.example", "content-type, x-client-type")
    assert "Access-Control-Allow-Origin" not in response
