"""A malformed JSON body is a 400 on every endpoint (core/common/parsers.py).
Every body below answered 500 through DRF's own parser."""

import pytest

pytestmark = pytest.mark.django_db

DEEP = "[" * 100_000
SURROGATE = '{"email": "a@b.test", "password": "x", "name": "\\ud800"}'
NUL = '{"email": "a@b.test", "password": "x\\u0000"}'


@pytest.mark.parametrize("body", [DEEP, SURROGATE, NUL], ids=["deep", "surrogate", "nul"])
def test_public_sign_in_answers_400(client, body):
    assert client.post("/api/auth/login/", data=body, content_type="application/json").status_code == 400


@pytest.mark.parametrize("body", [DEEP, '{"first_name": "\\udc00"}'], ids=["deep", "surrogate"])
def test_a_signed_in_write_answers_400(client, make_hospital, auth, body):
    hospital = make_hospital("Parser Hospital")
    headers = auth(hospital.admin.email)

    response = client.patch("/api/auth/me/", data=body, content_type="application/json", **headers)

    assert response.status_code == 400, response.content


def test_a_top_level_list_answers_400(client, make_hospital, auth):
    """Onboarding called request.data.get on it: a 500."""
    hospital = make_hospital("List Hospital")
    response = client.post("/api/patients/", data="[]", content_type="application/json", **auth(hospital.admin.email))
    assert response.status_code == 400, response.content


def test_a_nul_in_a_query_parameter_answers_400(client, make_hospital, auth):
    """Postgres refuses NUL in text: the patient search was a 500."""
    hospital = make_hospital("Query Hospital")
    response = client.get("/api/patients/", {"search": "a\x00"}, **auth(hospital.admin.email))
    assert response.status_code == 400, response.content
